/**
 * @cdm-ir/dsh-cad-tools — host-plane dsh tools that POST to the Python bridge
 * invoke API. Registers the constitution llm-55 set (including enabled=false)
 * stubs). HTTP /capabilities is the primary catalog; the dump fixture is fallback.
 * Collection is frozen for the process.
 */

import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  DEFAULT_CAD_MAX_PARALLEL_TOOL_CALLS,
  ENVELOPE_SCHEMA,
  classifyExecutionMode,
  concurrencySafeClassifier,
  describeTool,
  httpHasB2Schema,
  loadConstitutionIds,
  mergeCapabilityRows,
  projectJsonSchema,
  selectLlmTools,
  shouldForceConstitution,
  type CapabilityRow,
} from './catalog.ts'
import {
  dumpSearchPaths,
  fetchCapabilityRows,
  loadBridgeFile,
  loadDumpRows,
  resolveProjectId,
  invokeCapability,
  renderEnvelope,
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
}> {
  const dump = loadDumpRows(dumpSearchPaths(REPO_ROOT, runtimeRoot()))
  let http: Record<string, unknown>[] = []
  let httpError = ''
  if (bridge?.origin && projectId) {
    try {
      http = await fetchCapabilityRows(bridge.origin, projectId)
    } catch (error) {
      httpError = error instanceof Error ? error.message : String(error)
      console.warn(`[cad-tools] capabilities fetch skipped: ${httpError}`)
    }
  }
  const httpReady = httpHasB2Schema(http)
  if (http.length === 0 && dump.length === 0) {
    return { rows: [], source: httpError === '' ? 'empty' : `http-error:${httpError}`, httpReady: false }
  }
  if (httpReady) {
    return {
      rows: mergeCapabilityRows(http, []),
      source: 'http-b2',
      httpReady: true,
    }
  }
  if (http.length === 0) {
    return {
      rows: mergeCapabilityRows(dump, []),
      source: 'dump',
      httpReady: false,
    }
  }
  return {
    rows: mergeCapabilityRows(http, dump),
    source: 'http+dump',
    httpReady: false,
  }
}

function sanitizeToolName(capabilityId: string): string {
  return String(capabilityId).replace(/[^A-Za-z0-9_-]/g, '_')
}

function buildDefinition(
  row: CapabilityRow,
  bridge: ReturnType<typeof loadBridgeFile>,
): Record<string, unknown> {
  const rawHint = row.l2_hint.trim() !== '' ? row.l2_hint : readHintFile(row.capability_id)
  const hint = process.env.CDM_SKIP_TOOL_CONCURRENCY === '1'
    ? rawHint.replaceAll('只读可同轮并行。', '').replaceAll('独占执行。', '')
    : rawHint
  const definition: Record<string, unknown> = {
    // DeepSeek 等严格 provider 只接受 [a-zA-Z0-9_-]：对外注册名去掉点号。
    name: sanitizeToolName(row.capability_id),
    description: describeTool(row.purpose, hint),
    parameters: projectJsonSchema(row.input_schema),
    output: {
      schema: projectJsonSchema(ENVELOPE_SCHEMA),
      render(_args: unknown, value: unknown) {
        return [{ type: 'text', text: renderEnvelope(value) }]
      },
    },
    timeoutMs: Math.max(1000, Math.round(row.timeout_seconds * 1000)),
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
  const forceConstitution = shouldForceConstitution(loaded.httpReady)
  const picked = selectLlmTools(loaded.rows, {
    constitutionIds: loadConstitutionIds(REPO_ROOT),
    forceConstitution,
  })

  const registered: string[] = []
  const failed: { id: string; error: string }[] = []
  const descriptions: Record<string, string> = {}
  for (const row of picked.selected) {
    try {
      const definition = buildDefinition(row, bridge)
      ctx.tools.register(definition)
      registered.push(row.capability_id)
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

  const spotIds = ['ui.show_sheet', 'extract.axis_grid', 'view.object.browse']
  const parallel: string[] = []
  const exclusive: string[] = []
  for (const row of picked.selected) {
    if (classifyExecutionMode(row) === 'parallel') parallel.push(row.capability_id)
    else exclusive.push(row.capability_id)
  }
  writeFreeze(runtimeDir, {
    registered,
    skipped: picked.skipped,
    failed,
    source: loaded.source,
    httpReady: loaded.httpReady,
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

  console.log(`[cad-tools] frozen tools (${String(registered.length)}): ${registered.join(', ')}`)
}
