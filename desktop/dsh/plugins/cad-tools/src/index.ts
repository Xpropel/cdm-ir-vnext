/**
 * @cdm-ir/dsh-cad-tools — host-plane dsh tools that POST to the Python bridge
 * invoke API. Registers the constitution llm set (including enabled=false
 * stubs) under wire names. HTTP /capabilities is the primary catalog; the dump
 * fixture is fallback. Collection is frozen for the process.
 */

import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  DEFAULT_CAD_MAX_PARALLEL_TOOL_CALLS,
  ENVELOPE_SCHEMA,
  classifyExecutionMode,
  concurrencySafeClassifier,
  createIdRewriter,
  describeTool,
  httpHasB2Schema,
  loadConstitutionIds,
  mergeCapabilityRows,
  planWireNames,
  projectJsonSchema,
  sanitizeToolName,
  selectLlmTools,
  shouldForceConstitution,
  type CapabilityRow,
} from './catalog.ts'
import {
  dumpSearchPaths,
  fetchCapabilityRows,
  loadBridgeFile,
  loadDump,
  resolveProjectId,
  invokeCapability,
  renderEnvelope,
  toolTimeoutMs,
} from './invoke.ts'

export const name = 'cad-tools'
export const inject = ['tools']

const PLUGIN_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = join(PLUGIN_DIR, '..', '..', '..', '..', '..')
const HINTS_DIR = join(REPO_ROOT, 'cdm_ir', 'skills', 'system_docs', 'l2_hints')

function runtimeRoot(): string {
  return process.env.CADH_RUNTIME_DIR || process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
}

function readHintFile(capabilityId: string): string {
  try {
    return readFileSync(join(HINTS_DIR, `${capabilityId}.md`), 'utf8').trim()
  } catch {
    return ''
  }
}

function writeFreeze(runtimeDir: string, payload: Record<string, unknown>): void {
  mkdirSync(runtimeDir, { recursive: true })
  writeFileSync(join(runtimeDir, 'cad-tools-frozen.json'), `${JSON.stringify(payload, null, 2)}\n`)
}

async function loadRows(bridge: ReturnType<typeof loadBridgeFile>, projectId: string): Promise<{
  rows: CapabilityRow[]
  source: string
  httpReady: boolean
  httpError: string
  dumpPath: string
}> {
  const dump = loadDump(dumpSearchPaths(REPO_ROOT, runtimeRoot()))
  let http: Record<string, unknown>[] = []
  let httpError = ''
  if (bridge?.origin) {
    try {
      http = await fetchCapabilityRows(bridge.origin, projectId)
    } catch (error) {
      httpError = error instanceof Error ? error.message : String(error)
    }
  } else {
    httpError = 'desktop-bridge.json has no origin'
  }
  const base = { httpError, dumpPath: dump.path }
  const httpReady = httpHasB2Schema(http)
  if (http.length === 0 && dump.rows.length === 0) {
    return { ...base, rows: [], source: httpError === '' ? 'empty' : `http-error:${httpError}`, httpReady: false }
  }
  if (httpReady) {
    return {
      ...base,
      rows: mergeCapabilityRows(http, []),
      source: 'http-b2',
      httpReady: true,
    }
  }
  if (http.length === 0) {
    return {
      ...base,
      rows: mergeCapabilityRows(dump.rows, []),
      source: 'dump',
      httpReady: false,
    }
  }
  return {
    ...base,
    rows: mergeCapabilityRows(http, dump.rows),
    source: 'http+dump',
    httpReady: false,
  }
}

function warnSource(loaded: Awaited<ReturnType<typeof loadRows>>): void {
  if (loaded.source === 'dump') {
    console.warn(
      `[cad-tools] WARNING: live capabilities catalog unavailable (${loaded.httpError || 'no rows'}); `
      + `registering from dump ${loaded.dumpPath}. Capabilities added to Python after the dump was exported are missing; `
      + 'regenerate with desktop/dsh/scripts/export-capabilities-dump.py and restart the agent host.',
    )
  } else if (loaded.source === 'http+dump') {
    console.warn(`[cad-tools] live catalog rows lack schemas; merged with dump ${loaded.dumpPath}`)
  } else if (loaded.source !== 'http-b2') {
    console.warn(`[cad-tools] WARNING: no capabilities catalog (${loaded.source}); no CAD tools registered`)
  }
}

function buildDefinition(
  row: CapabilityRow,
  bridge: ReturnType<typeof loadBridgeFile>,
  rewrite: (text: string) => string,
): Record<string, unknown> {
  const rawHint = row.l2_hint.trim() !== '' ? row.l2_hint : readHintFile(row.capability_id)
  const hint = process.env.CDM_SKIP_TOOL_CONCURRENCY === '1'
    ? rawHint.replaceAll('只读可同轮并行。', '').replaceAll('独占执行。', '')
    : rawHint
  const toolName = sanitizeToolName(row.capability_id)
  const definition: Record<string, unknown> = {
    // DeepSeek 等严格 provider 只接受 [a-zA-Z0-9_-]：对外注册名去掉点号。
    name: toolName,
    description: rewrite(describeTool(row.purpose, hint)),
    parameters: projectJsonSchema(row.input_schema),
    output: {
      schema: projectJsonSchema(ENVELOPE_SCHEMA),
      render(_args: unknown, value: unknown) {
        return [{ type: 'text', text: renderEnvelope(value, rewrite) }]
      },
    },
    timeoutMs: toolTimeoutMs(row.capability_id, row.timeout_seconds),
    async execute(
      args: unknown,
      exec: { signal: AbortSignal; callId?: string; agent?: { id?: string } },
    ) {
      if (!bridge?.origin) {
        throw new Error('desktop-bridge.json is missing origin; Python invoke backend is not up')
      }
      const sessionId = typeof exec.agent?.id === 'string' ? exec.agent.id : ''
      return invokeCapability({
        origin: bridge.origin,
        token: typeof bridge.tool_invoke_token === 'string' ? bridge.tool_invoke_token : '',
        capabilityId: row.capability_id,
        toolName,
        arguments: args && typeof args === 'object' ? args as Record<string, unknown> : {},
        sessionId,
        dshCallId: typeof exec.callId === 'string' ? exec.callId : '',
        dshSessionId: sessionId,
        signal: exec.signal,
      })
    },
  }
  const classifier = concurrencySafeClassifier(row)
  if (classifier) definition.isConcurrencySafe = classifier
  return definition
}

export async function apply(ctx: {
  tools: { register: (definition: Record<string, unknown>) => unknown }
}): Promise<void> {
  const runtimeDir = runtimeRoot()
  const bridge = loadBridgeFile(runtimeDir)
  const projectId = resolveProjectId(bridge)
  const loaded = await loadRows(bridge, projectId)
  warnSource(loaded)
  const forceConstitution = shouldForceConstitution(loaded.httpReady)
  const picked = selectLlmTools(loaded.rows, {
    constitutionIds: loadConstitutionIds(REPO_ROOT),
    forceConstitution,
  })

  const plan = planWireNames(picked.selected.map((row) => row.capability_id))
  const rewrite = createIdRewriter(plan.wireNames)
  const failed: { id: string; error: string }[] = []
  for (const collision of plan.collisions) {
    console.warn(
      `[cad-tools] WARNING: tool-name collision on ${collision.name}: keeping ${collision.kept}, `
      + `skipping ${collision.dropped.join(', ')}`,
    )
    for (const id of collision.dropped) {
      failed.push({ id, error: `wire name ${collision.name} already taken by ${collision.kept}` })
    }
  }

  const registered: string[] = []
  const registeredRows: CapabilityRow[] = []
  const wireNames: Record<string, string> = {}
  const descriptions: Record<string, string> = {}
  for (const row of picked.selected) {
    const toolName = sanitizeToolName(row.capability_id)
    if (plan.wireNames[toolName] !== row.capability_id || Object.hasOwn(wireNames, toolName)) continue
    try {
      const definition = buildDefinition(row, bridge, rewrite)
      ctx.tools.register(definition)
      registered.push(row.capability_id)
      registeredRows.push(row)
      wireNames[toolName] = row.capability_id
      if (typeof definition.description === 'string') {
        descriptions[row.capability_id] = definition.description
      }
    } catch (error) {
      failed.push({
        id: row.capability_id,
        error: error instanceof Error ? error.message : String(error),
      })
      console.warn(`[cad-tools] skip ${row.capability_id}: ${failed[failed.length - 1].error}`)
    }
  }

  const spotIds = ['ui.show_sheet', 'extract.sheet_census', 'view.object.browse']
  const parallel: string[] = []
  const exclusive: string[] = []
  for (const row of registeredRows) {
    if (classifyExecutionMode(row) === 'parallel') parallel.push(row.capability_id)
    else exclusive.push(row.capability_id)
  }
  writeFreeze(runtimeDir, {
    registered,
    wireNames: Object.fromEntries(Object.entries(wireNames).sort(([left], [right]) => left.localeCompare(right))),
    skipped: picked.skipped,
    failed,
    collisions: plan.collisions,
    source: loaded.source,
    httpReady: loaded.httpReady,
    httpError: loaded.httpError,
    dumpPath: loaded.dumpPath,
    forceConstitution,
    projectId,
    count: registered.length,
    maxParallelToolCalls: DEFAULT_CAD_MAX_PARALLEL_TOOL_CALLS,
    concurrency: { parallel, exclusive },
    descriptions: Object.fromEntries(
      spotIds
        .filter((id) => typeof descriptions[id] === 'string')
        .map((id) => [id, descriptions[id]]),
    ),
  })

  console.log(`[cad-tools] frozen tools (${String(registered.length)}, source=${loaded.source}): ${registered.join(', ')}`)
}
