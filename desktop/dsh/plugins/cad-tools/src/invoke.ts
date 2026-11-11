import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

export interface BridgeFile {
  origin?: string
  host?: string
  port?: number
  project_id?: string
  tool_invoke_token?: string
}

export function loadBridgeFile(runtimeDir: string): BridgeFile | null {
  const path = process.env.CDM_DESKTOP_BRIDGE_JSON || join(runtimeDir, 'desktop-bridge.json')
  if (!existsSync(path)) return null
  try {
    const parsed = JSON.parse(readFileSync(path, 'utf8')) as unknown
    if (parsed === null || typeof parsed !== 'object') return null
    return parsed as BridgeFile
  } catch {
    return null
  }
}

export function resolveProjectId(bridge: BridgeFile | null): string {
  if (typeof process.env.CDM_DSH_PROJECT_ID === 'string' && process.env.CDM_DSH_PROJECT_ID !== '') {
    return process.env.CDM_DSH_PROJECT_ID
  }
  if (typeof bridge?.project_id === 'string' && bridge.project_id !== '') {
    return bridge.project_id
  }
  return ''
}

export function parseCapabilityEnvelope(text: string): Record<string, unknown>[] {
  const parsed = JSON.parse(text) as { result?: unknown } | unknown[]
  const rows = Array.isArray(parsed)
    ? parsed
    : Array.isArray((parsed as { result?: unknown }).result)
      ? (parsed as { result: unknown[] }).result
      : []
  return rows.filter((row): row is Record<string, unknown> => row !== null && typeof row === 'object')
}

export function loadDump(paths: readonly string[]): { rows: Record<string, unknown>[]; path: string } {
  for (const path of paths) {
    if (!path || !existsSync(path)) continue
    try {
      return { rows: parseCapabilityEnvelope(readFileSync(path, 'utf8')), path }
    } catch {
      continue
    }
  }
  return { rows: [], path: '' }
}

export function loadDumpRows(paths: readonly string[]): Record<string, unknown>[] {
  return loadDump(paths).rows
}

export function dumpSearchPaths(repoRoot: string, runtimeDir: string): string[] {
  const envPath = process.env.CDM_CAPABILITIES_DUMP
  return [
    typeof envPath === 'string' ? envPath : '',
    join(repoRoot, 'desktop', 'dsh', 'fixtures', 'capabilities.dump.json'),
    join(runtimeDir, 'capabilities.dump.json'),
    join(runtimeDir, 'p2-a', 'capabilities.dump.json'),
  ].filter((path) => path !== '')
}

export const CAPABILITIES_FETCH_TIMEOUT_MS = 5000

/**
 * Floor for ui.catalog.* tools. Their bridge budget (10 s) covers the executor only;
 * the host also waits for the per-call registry build and digest hash (~4-7 s typical,
 * far more while boot warmups still run).
 */
export const CATALOG_TOOL_MIN_TIMEOUT_MS = 30_000

export function toolTimeoutMs(capabilityId: string, timeoutSeconds: number): number {
  const budget = Math.max(1000, Math.round(timeoutSeconds * 1000))
  return capabilityId.startsWith('ui.catalog.') ? Math.max(budget, CATALOG_TOOL_MIN_TIMEOUT_MS) : budget
}

export interface FetchCapabilityOptions {
  signal?: AbortSignal
  timeoutMs?: number
  retries?: number
  retryDelayMs?: number
  fetchImpl?: typeof fetch
}

/** Without project_id the bridge serves the project-independent registry the dump is built from. */
export function capabilitiesUrl(origin: string, projectId = ''): string {
  const base = `${origin.replace(/\/$/, '')}/api/v1/capabilities`
  return projectId === '' ? base : `${base}?project_id=${encodeURIComponent(projectId)}`
}

function fetchErrorMessage(error: unknown): string {
  if (!(error instanceof Error)) return String(error)
  const cause = (error as { cause?: { code?: unknown; message?: unknown } }).cause
  const detail = typeof cause?.code === 'string' ? cause.code : typeof cause?.message === 'string' ? cause.message : ''
  return detail === '' ? error.message : `${error.message} (${detail})`
}

/** Bounded so a cold bridge cannot stall host boot; 4xx is final, network errors and 5xx retry. */
export async function fetchCapabilityRows(
  origin: string,
  projectId = '',
  options: FetchCapabilityOptions = {},
): Promise<Record<string, unknown>[]> {
  const fetchImpl = options.fetchImpl ?? fetch
  const timeoutMs = options.timeoutMs ?? CAPABILITIES_FETCH_TIMEOUT_MS
  const attempts = 1 + Math.max(0, options.retries ?? 1)
  const url = capabilitiesUrl(origin, projectId)
  let lastError = ''
  let attempt = 0
  while (attempt < attempts) {
    attempt += 1
    if (attempt > 1) await new Promise((resolve) => setTimeout(resolve, options.retryDelayMs ?? 300))
    const timeout = AbortSignal.timeout(timeoutMs)
    const signal = options.signal ? AbortSignal.any([options.signal, timeout]) : timeout
    let status = 0
    let text = ''
    try {
      const response = await fetchImpl(url, { signal, headers: { accept: 'application/json' } })
      status = response.status
      text = await response.text()
    } catch (error) {
      if (options.signal?.aborted) throw error
      lastError = timeout.aborted
        ? `capabilities fetch timed out after ${String(timeoutMs)} ms`
        : `capabilities fetch failed: ${fetchErrorMessage(error)}`
      continue
    }
    if (status >= 200 && status < 300) return parseCapabilityEnvelope(text)
    lastError = `capabilities HTTP ${String(status)}`
    if (status < 500) break
  }
  throw new Error(attempt > 1 ? `${lastError} (${String(attempt)} attempts)` : lastError)
}

export interface ToolEnvelope {
  ok: boolean
  status: 'ok' | 'empty' | 'truncated' | 'error' | string
  capability_id: string
  summary: string
  data?: Record<string, unknown> | null
  counts?: Record<string, unknown>
  refs?: Record<string, unknown>
  page?: Record<string, unknown> | null
  warnings?: unknown
  next_hints?: unknown
  error?: { code?: string; message?: string; recovery_hint?: string; details?: unknown } | null
  provenance?: Record<string, unknown> | null
  emitted_fact_refs?: string[]
}

export function isToolEnvelope(value: unknown): value is ToolEnvelope {
  if (value === null || typeof value !== 'object') return false
  const row = value as Record<string, unknown>
  return typeof row.ok === 'boolean'
    && typeof row.status === 'string'
    && typeof row.summary === 'string'
    && typeof row.capability_id === 'string'
}

export function wrapTransportError(
  capabilityId: string,
  code: string,
  message: string,
): ToolEnvelope {
  const recovery = code === 'not_enabled'
    ? `本波未启用 ${capabilityId}。轴网用 extract.axis_grid；柱和板用 extract.column_extractor / extract.slab_extractor；页/区/图签用 extract.sheet_census / extract.region_extractor / extract.title_block_extractor。不要重试同一 stub。`
    : '先核对参数或改用宪法内工具，不要根据猜测编造结果。'
  return {
    ok: false,
    status: 'error',
    capability_id: capabilityId,
    summary: `${capabilityId} 失败：${message}`,
    data: null,
    counts: { returned: 0, truncated: false },
    refs: { facts: [], derivations: [], artifacts: [], objects: [], drafts: [] },
    page: null,
    warnings: [],
    next_hints: [],
    error: { code, message, recovery_hint: recovery },
  }
}

function refsAreEmpty(refs: unknown): boolean {
  if (refs === null || typeof refs !== 'object') return true
  return Object.values(refs as Record<string, unknown>).every((item) => !Array.isArray(item) || item.length === 0)
}

export function slimEnvelope(value: ToolEnvelope): Record<string, unknown> {
  const out: Record<string, unknown> = { ...value }
  if (refsAreEmpty(out.refs)) delete out.refs
  if (out.page == null) delete out.page
  return out
}

/** `rewrite` maps dotted ids to wire names; the same text feeds the model and the renderer card. */
export function renderEnvelope(value: unknown, rewrite: (text: string) => string = (text) => text): string {
  if (!isToolEnvelope(value)) {
    return rewrite(JSON.stringify(value, null, 2))
  }
  const lines = [value.summary]
  const hint = value.error?.recovery_hint
  if (typeof hint === 'string' && hint !== '') {
    lines.push(hint)
  }
  lines.push(JSON.stringify(slimEnvelope(value), null, 2))
  return rewrite(lines.join('\n'))
}

export async function invokeCapability(input: {
  origin: string
  token: string
  capabilityId: string
  /** Name the model called; used in thrown errors, which bypass output.render. */
  toolName?: string
  arguments: Record<string, unknown>
  sessionId: string
  dshCallId: string
  dshSessionId: string
  signal: AbortSignal
}): Promise<unknown> {
  const headers: Record<string, string> = {
    'content-type': 'application/json',
    accept: 'application/json',
  }
  if (input.token !== '') {
    headers['X-CDM-Tool-Invoke-Token'] = input.token
    headers.authorization = `Bearer ${input.token}`
  }
  const response = await fetch(`${input.origin.replace(/\/$/, '')}/api/v1/tools/invoke`, {
    method: 'POST',
    headers,
    signal: input.signal,
    body: JSON.stringify({
      capability_id: input.capabilityId,
      arguments: input.arguments,
      session_id: input.sessionId,
      dsh_call_id: input.dshCallId,
      dsh_session_id: input.dshSessionId,
    }),
  })
  const text = await response.text()
  const label = input.toolName || input.capabilityId
  let body: {
    ok?: boolean
    is_error?: boolean
    value?: unknown
    error?: { code?: string; message?: string }
    warnings?: unknown
  }
  try {
    body = JSON.parse(text) as typeof body
  } catch {
    throw new Error(`invoke ${label} returned non-JSON HTTP ${String(response.status)}`)
  }
  if (!response.ok) {
    throw new Error(`invoke ${label} HTTP ${String(response.status)}: ${body.error?.message || text.slice(0, 200)}`)
  }
  if (body.is_error) {
    const code = body.error?.code || 'internal'
    const message = body.error?.message || 'capability returned is_error'
    return wrapTransportError(input.capabilityId, code, message)
  }
  if (isToolEnvelope(body.value)) return body.value
  return body.value === undefined ? body : body.value
}
