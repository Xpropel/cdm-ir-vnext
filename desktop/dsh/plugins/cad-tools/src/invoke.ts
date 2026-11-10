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

export function loadDumpRows(paths: readonly string[]): Record<string, unknown>[] {
  for (const path of paths) {
    if (!path || !existsSync(path)) continue
    try {
      return parseCapabilityEnvelope(readFileSync(path, 'utf8'))
    } catch {
      continue
    }
  }
  return []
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

export async function fetchCapabilityRows(
  origin: string,
  projectId: string,
  signal?: AbortSignal,
): Promise<Record<string, unknown>[]> {
  const url = `${origin.replace(/\/$/, '')}/api/v1/capabilities?project_id=${encodeURIComponent(projectId)}`
  const response = await fetch(url, { signal, headers: { accept: 'application/json' } })
  const text = await response.text()
  if (!response.ok) {
    throw new Error(`capabilities HTTP ${String(response.status)}`)
  }
  return parseCapabilityEnvelope(text)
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
    ? `本波未启用 ${capabilityId}。轴网用 extract.axis_grid；页/区/图签用 extract.sheet_census / extract.region_extractor / extract.title_block_extractor。不要重试同一 stub。`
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

export function renderEnvelope(value: unknown): string {
  if (!isToolEnvelope(value)) {
    return JSON.stringify(value, null, 2)
  }
  const lines = [value.summary]
  const hint = value.error?.recovery_hint
  if (typeof hint === 'string' && hint !== '') {
    lines.push(hint)
  }
  lines.push(JSON.stringify(slimEnvelope(value), null, 2))
  return lines.join('\n')
}

export async function invokeCapability(input: {
  origin: string
  token: string
  capabilityId: string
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
    throw new Error(`invoke ${input.capabilityId} returned non-JSON HTTP ${String(response.status)}`)
  }
  if (!response.ok) {
    throw new Error(`invoke ${input.capabilityId} HTTP ${String(response.status)}: ${body.error?.message || text.slice(0, 200)}`)
  }
  if (body.is_error) {
    const code = body.error?.code || 'internal'
    const message = body.error?.message || 'capability returned is_error'
    return wrapTransportError(input.capabilityId, code, message)
  }
  if (isToolEnvelope(body.value)) return body.value
  return body.value === undefined ? body : body.value
}
