#!/usr/bin/env node
/**
 * Isolated tool-concurrency evidence. Refuses demo ports 18765 / 13080 / 5173.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { sanitizeToolName } from '../plugins/cad-tools/src/catalog.ts'
import { dshRpc, waitForHost } from './rpc.mjs'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..', '..')
const OUT_DIR = process.env.CDM_CONCURRENCY_EVIDENCE
  || join(REPO_ROOT, '.runtime', 'tool-concurrency')
const HOST_JSON = process.env.CDM_IR_RUNTIME_DIR
  ? join(process.env.CDM_IR_RUNTIME_DIR, 'dsh-host.json')
  : join(OUT_DIR, 'dsh-host.json')
const BRIDGE_JSON = process.env.CDM_DESKTOP_BRIDGE_JSON
  || (process.env.CDM_IR_RUNTIME_DIR
    ? join(process.env.CDM_IR_RUNTIME_DIR, 'desktop-bridge.json')
    : join(OUT_DIR, 'desktop-bridge.json'))
const DEMO_PORTS = new Set([18765, 13080, 5173])
const READ_PROMPT = '这个项目有几张图、当前界面什么状态、方案里有哪些文档？请在同一轮同时调用相互独立的只读查询，不要改界面，不要提取。'
const WRITE_PROMPT = '请调用 extract_axis_grid 提取轴网，并在同一轮再读一次 ui_state_get。不要打开或切换图纸。'

function readJson(path) {
  if (!existsSync(path)) return null
  try {
    return JSON.parse(readFileSync(path, 'utf8'))
  } catch {
    return null
  }
}

function writeJson(path, value) {
  mkdirSync(dirname(path), { recursive: true })
  writeFileSync(path, `${JSON.stringify(value, null, 2)}\n`)
}

function originPort(origin) {
  try {
    return Number(new URL(origin).port)
  } catch {
    return 0
  }
}

function dshOrigin() {
  if (process.env.CDM_CONCURRENCY_DSH) return process.env.CDM_CONCURRENCY_DSH.replace(/\/$/, '')
  const file = readJson(HOST_JSON)
  return typeof file?.origin === 'string' ? file.origin.replace(/\/$/, '') : ''
}

function bridgeOrigin() {
  if (process.env.CDM_CONCURRENCY_BRIDGE) return process.env.CDM_CONCURRENCY_BRIDGE.replace(/\/$/, '')
  const file = readJson(BRIDGE_JSON)
  return typeof file?.origin === 'string' ? file.origin.replace(/\/$/, '') : ''
}

function eventOf(entry) {
  return entry?.event && typeof entry.event === 'object' ? entry.event : entry
}

function toolName(event) {
  const data = event?.data && typeof event.data === 'object' ? event.data : {}
  return String(data.name || data.tool || data.toolName || '')
}

function callId(event) {
  const data = event?.data && typeof event.data === 'object' ? event.data : {}
  if (typeof data.callId === 'string' && data.callId !== '') return data.callId
  const message = data.message && typeof data.message === 'object' ? data.message : {}
  const source = message.source && typeof message.source === 'object' ? message.source : {}
  if (typeof source.callId === 'string' && source.callId !== '') return source.callId
  const content = Array.isArray(message.content) ? message.content : []
  for (const item of content) {
    if (item && typeof item.toolCallId === 'string' && item.toolCallId !== '') return item.toolCallId
  }
  return ''
}

function collectSpans(events) {
  const byId = new Map()
  for (const raw of events) {
    const event = eventOf(raw)
    const type = String(event?.type || raw?.type || '')
    const time = Number(event?.time ?? raw?.time)
    if (!Number.isFinite(time)) continue
    const id = callId(event) || `${type}:${String(time)}`
    const name = toolName(event)
    if (type === 'tool/call') {
      const row = byId.get(id) || { callId: id, name, start: time, end: null }
      row.name = name || row.name
      row.start = time
      byId.set(id, row)
    } else if (type === 'tool/result') {
      const row = byId.get(id) || { callId: id, name, start: null, end: time }
      row.name = name || row.name
      row.end = time
      byId.set(id, row)
    }
  }
  return [...byId.values()].filter((row) => row.start != null && row.end != null)
}

function overlap(left, right) {
  return left.start < right.end && right.start < left.end
}

function overlapPairs(spans) {
  const pairs = []
  for (let i = 0; i < spans.length; i += 1) {
    for (let j = i + 1; j < spans.length; j += 1) {
      if (overlap(spans[i], spans[j])) {
        pairs.push({
          a: spans[i].name,
          b: spans[j].name,
          a_start: spans[i].start,
          a_end: spans[i].end,
          b_start: spans[j].start,
          b_end: spans[j].end,
        })
      }
    }
  }
  return pairs
}

async function waitForReply(origin, sessionId, timeoutMs = 180000) {
  const started = Date.now()
  let last = []
  while (Date.now() - started < timeoutMs) {
    const history = await dshRpc(origin, 'session.history', { sessionId })
    const events = history?.events || []
    last = events
    const ended = events.some((entry) => eventOf(entry)?.type === 'turn/end')
    if (ended) return events
    await new Promise((resolve) => setTimeout(resolve, 1500))
  }
  return last
}

async function invokeReadonly(origin, token, sessionId, capabilityId) {
  const headers = { accept: 'application/json', 'content-type': 'application/json' }
  if (token) {
    headers['X-CDM-Tool-Invoke-Token'] = token
    headers.authorization = `Bearer ${token}`
  }
  const response = await fetch(`${origin}/api/v1/tools/invoke`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      capability_id: capabilityId,
      arguments: {},
      session_id: sessionId,
      dsh_call_id: `baseline:${capabilityId}`,
    }),
  })
  const body = await response.json()
  return body?.value ?? body
}

function stripVolatile(value) {
  if (Array.isArray(value)) return value.map(stripVolatile)
  if (value && typeof value === 'object') {
    const out = {}
    for (const [key, item] of Object.entries(value)) {
      if (key === 'provenance' || key === 'started_at' || key === 'finished_at') continue
      out[key] = stripVolatile(item)
    }
    return out
  }
  return value
}

const dsh = dshOrigin()
const bridge = bridgeOrigin()
if (!dsh || !bridge) {
  throw new Error('isolated dsh/bridge origins missing; set CDM_CONCURRENCY_DSH / CDM_CONCURRENCY_BRIDGE')
}
if (DEMO_PORTS.has(originPort(dsh)) || DEMO_PORTS.has(originPort(bridge))) {
  throw new Error(`refusing demo ports: dsh=${dsh} bridge=${bridge}`)
}

await waitForHost(dsh, 15000)
const describe = await dshRpc(dsh, 'host.describe', {})
const models = await dshRpc(dsh, 'llm.models', {})
const qwen = (models?.groups || []).flatMap((group) => (group.models || []).map((model) => ({
  provider: group.id,
  id: model.id,
  name: model.name,
}))).find((row) => row.id === 'qwen3.8-max' || row.name === 'qwen3.8-max')

const created = await dshRpc(dsh, 'session.create', { agentPreset: 'drawing' })
const sessionId = created.sessionId
if (qwen) {
  await dshRpc(dsh, 'session.selectModel', {
    sessionId,
    provider: qwen.provider,
    model: qwen.id,
  })
}

const bridgeFile = readJson(BRIDGE_JSON) || {}
const token = typeof bridgeFile.tool_invoke_token === 'string' ? bridgeFile.tool_invoke_token : ''
let bridgeSessionId = sessionId
try {
  const createdBridge = await fetch(`${bridge}/api/v1/sessions`, {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: JSON.stringify({
      project_id: process.env.CDM_DSH_PROJECT_ID || 'Y-7-structure',
      drawing_id: process.env.CDM_DSH_DRAWING_ID || 'B03',
      provider: 'qwen38-max',
    }),
  })
  const createdBody = await createdBridge.json()
  if (createdBody?.result?.session_id) bridgeSessionId = createdBody.result.session_id
} catch {
  /* keep dsh session id */
}
const baseline = {}
for (const id of ['ui.catalog.sheets', 'ui.state.get', 'plan.list']) {
  try {
    baseline[id] = await invokeReadonly(bridge, token, bridgeSessionId, id)
  } catch (error) {
    baseline[id] = { error: error instanceof Error ? error.message : String(error) }
  }
}

await dshRpc(dsh, 'session.prompt', {
  sessionId,
  mode: 'queue',
  content: [{ type: 'text', text: READ_PROMPT }],
})
const readEvents = await waitForReply(dsh, sessionId)
const readMaxSeq = Math.max(0, ...readEvents.map((entry) => Number(eventOf(entry)?.seq || 0)))
const readSpans = collectSpans(readEvents)
const readOverlaps = overlapPairs(readSpans)

await dshRpc(dsh, 'session.prompt', {
  sessionId,
  mode: 'queue',
  content: [{ type: 'text', text: WRITE_PROMPT }],
})
const allAfterWrite = await waitForReply(dsh, sessionId)
const writeEvents = allAfterWrite.filter((entry) => Number(eventOf(entry)?.seq || 0) > readMaxSeq)
const writeSpans = collectSpans(writeEvents)
const writeOverlaps = overlapPairs(writeSpans)
const isExclusive = (name) => {
  const wire = sanitizeToolName(String(name || ''))
  return wire.startsWith('extract_') || wire === 'ui_show_sheet' || wire === 'workspace_compose'
}
const exclusiveNames = writeSpans.filter((row) => isExclusive(row.name))
const exclusiveOverlap = writeOverlaps.filter((pair) => isExclusive(pair.a) || isExclusive(pair.b))

const after = {}
for (const id of ['ui.catalog.sheets', 'ui.state.get', 'plan.list']) {
  try {
    after[id] = await invokeReadonly(bridge, token, bridgeSessionId, id)
  } catch (error) {
    after[id] = { error: error instanceof Error ? error.message : String(error) }
  }
}
const determinism = Object.fromEntries(
  Object.keys(baseline).map((id) => [
    id,
    JSON.stringify(stripVolatile(baseline[id])) === JSON.stringify(stripVolatile(after[id])),
  ]),
)

const frozen = readJson(join(OUT_DIR, 'cad-tools-frozen.json'))
  || readJson(join(process.env.CDM_IR_RUNTIME_DIR || OUT_DIR, 'cad-tools-frozen.json'))

const report = {
  ok: readOverlaps.length > 0 && exclusiveOverlap.length === 0,
  dsh,
  bridge,
  sessionId,
  model: qwen || describe?.model || null,
  maxParallelToolCalls: 4,
  frozenConcurrency: frozen?.concurrency || null,
  read: {
    prompt: READ_PROMPT,
    spans: readSpans,
    overlaps: readOverlaps,
  },
  write: {
    prompt: WRITE_PROMPT,
    spans: writeSpans,
    overlaps: writeOverlaps,
    exclusiveNames: exclusiveNames.map((row) => row.name),
    exclusiveOverlapped: exclusiveOverlap,
  },
  determinism,
}

mkdirSync(OUT_DIR, { recursive: true })
writeJson(join(OUT_DIR, 'events-read.json'), readEvents)
writeJson(join(OUT_DIR, 'events-write.json'), writeEvents)
writeJson(join(OUT_DIR, 'timeline.json'), {
  readSpans,
  readOverlaps,
  writeSpans,
  writeOverlaps,
  exclusiveOverlap,
})
writeJson(join(OUT_DIR, 'determinism.json'), { baseline, after, match: determinism })
writeJson(join(OUT_DIR, 'evidence.json'), report)

const lines = [
  '# Tool concurrency timeline',
  '',
  `dsh=${dsh} bridge=${bridge} session=${sessionId}`,
  `read overlaps: ${String(readOverlaps.length)}`,
  `exclusive overlaps: ${String(exclusiveOverlap.length)}`,
  '',
  '| phase | tool | start | end | duration_ms |',
  '| --- | --- | ---: | ---: | ---: |',
  ...readSpans.map((row) => `| read | ${row.name} | ${row.start} | ${row.end} | ${row.end - row.start} |`),
  ...writeSpans.map((row) => `| write | ${row.name} | ${row.start} | ${row.end} | ${row.end - row.start} |`),
  '',
]
writeFileSync(join(OUT_DIR, 'timeline.md'), `${lines.join('\n')}\n`)
console.log(JSON.stringify({
  ok: report.ok,
  readOverlaps: readOverlaps.length,
  exclusiveOverlapped: exclusiveOverlap.length,
  determinism,
  out: OUT_DIR,
}, null, 2))
if (!report.ok) process.exitCode = 2
