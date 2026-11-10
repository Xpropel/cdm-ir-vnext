#!/usr/bin/env node
/**
 * Unrestrict live checks. Does not print secrets.
 * Expects isolated bridge + sidecar already up. Only records evidence.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dshRpc, waitForHost } from './rpc.mjs'
import {
  CONSTITUTION_CAPABILITY_IDS,
  DRAWING_NATIVE_TOOL_IDS,
  sanitizeToolName,
} from '../plugins/cad-tools/src/catalog.ts'
import { personaSectionBytes } from '../plugins/cad-persona/src/sections.ts'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..', '..')
const SNAPSHOT_DIR = process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
const OUT_DIR = process.env.CDM_UNRESTRICT_EVIDENCE || join(REPO_ROOT, '.runtime', 'unrestrict')
const PROJECT_ID = process.env.CDM_DSH_PROJECT_ID || 'Y-7-structure'
const PROJECT_ROOT = process.env.CDM_UNRESTRICT_PROJECT_ROOT
  || join(REPO_ROOT, '.runtime', 'desktop-projects', PROJECT_ID)
const READ_REL = join('notes', 'unrestrict-read-me.txt')
const READ_ABS = join(PROJECT_ROOT, READ_REL)
const READ_MARK = 'UNRESTRICT_READ_OK'
const BASH_MARK = 'hello'

const BRIDGE_JSON = join(SNAPSHOT_DIR, 'desktop-bridge.json')
const HOST_JSON = join(SNAPSHOT_DIR, 'dsh-host.json')

const REQUIRED_NATIVE = [
  'bash',
  'read',
  'write',
  'edit',
  'glob',
  'grep',
  'read_image',
  'str_replace_editor',
  'todo_write',
  'web_search',
  'web_fetch',
  'run_code',
]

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

function bridgeOrigin() {
  if (typeof process.env.CDM_UNRESTRICT_BRIDGE === 'string' && process.env.CDM_UNRESTRICT_BRIDGE !== '') {
    return process.env.CDM_UNRESTRICT_BRIDGE.replace(/\/$/, '')
  }
  const file = readJson(BRIDGE_JSON)
  return typeof file?.origin === 'string' ? file.origin.replace(/\/$/, '') : 'http://127.0.0.1:18765'
}

function dshOrigin() {
  if (typeof process.env.CDM_UNRESTRICT_DSH === 'string' && process.env.CDM_UNRESTRICT_DSH !== '') {
    return process.env.CDM_UNRESTRICT_DSH.replace(/\/$/, '')
  }
  const file = readJson(HOST_JSON)
  return typeof file?.origin === 'string' ? file.origin.replace(/\/$/, '') : 'http://127.0.0.1:13080'
}

async function bridge(method, path, body) {
  const headers = { accept: 'application/json' }
  const init = { method, headers }
  if (body !== undefined) {
    headers['content-type'] = 'application/json'
    init.body = JSON.stringify(body)
  }
  const response = await fetch(`${bridgeOrigin()}${path}`, init)
  const text = await response.text()
  let parsed
  try {
    parsed = JSON.parse(text)
  } catch {
    throw new Error(`${path} HTTP ${String(response.status)} non-JSON`)
  }
  if (!response.ok) {
    throw new Error(`${path} HTTP ${String(response.status)}: ${text.slice(0, 240)}`)
  }
  return parsed
}

function toolCards(items) {
  return (items || []).filter((item) => item && item.kind === 'tool_card')
}

function assistantText(items) {
  return (items || [])
    .filter((item) => item && item.kind === 'assistant' && typeof item.text === 'string')
    .map((item) => item.text)
    .join('\n')
}

/** Wire form, so dotted ids from the bridge and underscore names from the host compare equal. */
function cardId(card) {
  return sanitizeToolName(String(card.capability_id || card.name || ''))
}

function startSheetAck(origin, projectId, clientId, ackPath) {
  const controller = new AbortController()
  const acks = []
  const run = (async () => {
    const response = await fetch(
      `${origin}/api/v1/ui/events?project_id=${encodeURIComponent(projectId)}&client_id=${encodeURIComponent(clientId)}`,
      { headers: { accept: 'text/event-stream' }, signal: controller.signal },
    )
    if (!response.ok || !response.body) return
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let eventName = ''
    let dataLines = []
    while (true) {
      const chunk = await reader.read()
      if (chunk.done) break
      buffer += decoder.decode(chunk.value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''
      for (const line of lines) {
        if (line.startsWith('event:')) eventName = line.slice(6).trim()
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
        else if (line.trim() === '') {
          if (eventName === 'display_command' && dataLines.length > 0) {
            let payload = {}
            try { payload = JSON.parse(dataLines.join('\n')) } catch { payload = {} }
            const requestId = String(payload.request_id || '')
            if (requestId !== '') {
              try {
                const ackResponse = await fetch(`${origin}/api/v1/ui/ack`, {
                  method: 'POST',
                  headers: { 'content-type': 'application/json', accept: 'application/json' },
                  body: JSON.stringify({ request_id: requestId, client_id: clientId, status: 'applied' }),
                })
                const ackBody = await ackResponse.json()
                acks.push({ request_id: requestId, ack: ackBody, command: payload })
              } catch (error) {
                acks.push({
                  request_id: requestId,
                  error: error instanceof Error ? error.message : String(error),
                  command: payload,
                })
              }
              writeFileSync(ackPath, `${acks.map((row) => JSON.stringify(row)).join('\n')}\n`)
            }
          }
          eventName = ''
          dataLines = []
        }
      }
    }
  })().catch(() => {})
  return { controller, acks, done: run }
}

async function waitIdle(sessionId, timeoutMs) {
  const deadline = Date.now() + timeoutMs
  let snapshot = null
  while (Date.now() < deadline) {
    snapshot = await bridge('GET', `/api/v1/sessions/${encodeURIComponent(sessionId)}/events`)
    const status = snapshot?.result?.status
    if (status === 'completed' || status === 'idle') return snapshot
    await new Promise((resolveWait) => setTimeout(resolveWait, 2000))
  }
  return snapshot
}

async function turn(sessionId, text, timeoutMs = 180000) {
  await bridge('POST', `/api/v1/sessions/${encodeURIComponent(sessionId)}/messages`, { text })
  return waitIdle(sessionId, timeoutMs)
}

function loadCatalog() {
  const freeze = readJson(join(SNAPSHOT_DIR, 'cad-tools-frozen.json'))
  const visibleSnap = readJson(join(SNAPSHOT_DIR, 'drawing-tools-visible.json'))
  const allowSnap = readJson(join(SNAPSHOT_DIR, 'drawing-tools-allow.json'))
  const visible = Array.isArray(visibleSnap?.visible) ? visibleSnap.visible : []
  const cad = Array.isArray(freeze?.registered) ? freeze.registered : []
  const missingNative = REQUIRED_NATIVE.filter((name) => !visible.includes(name))
  const missingCad = CONSTITUTION_CAPABILITY_IDS.filter(
    (id) => !visible.includes(sanitizeToolName(id)) && !cad.includes(id),
  )
  return {
    source: visible.length > 0 ? 'drawing-tools-visible.json' : 'cad-tools-frozen.json',
    via: visibleSnap?.via || null,
    visible,
    visibleCount: visible.length,
    cadRegistered: cad,
    cadCount: cad.length,
    intendedNatives: [...DRAWING_NATIVE_TOOL_IDS],
    requiredNativePresent: missingNative.length === 0,
    missingNative,
    missingCad,
    cadAllRegistered: missingCad.length === 0,
    allowMode: allowSnap?.mode || null,
    snapshotMode: visibleSnap?.mode || null,
    snapshot: visibleSnap,
    allow: allowSnap,
    freeze,
  }
}

mkdirSync(OUT_DIR, { recursive: true })
mkdirSync(join(PROJECT_ROOT, 'notes'), { recursive: true })
writeFileSync(READ_ABS, `unrestrict read fixture\nmark: ${READ_MARK}\n`)

writeJson(join(OUT_DIR, 'persona-bytes.json'), {
  bytes: personaSectionBytes(),
  budget: 4096,
})

const origin = dshOrigin()
const isolatedPorts = {
  dsh: origin,
  bridge: bridgeOrigin(),
  snapshotDir: SNAPSHOT_DIR,
  evidenceDir: OUT_DIR,
}
writeJson(join(OUT_DIR, 'origins.json'), isolatedPorts)
if (origin.includes(':13080') || bridgeOrigin().includes(':18765')) {
  throw new Error(`refusing to use user demo ports: dsh=${origin} bridge=${bridgeOrigin()}`)
}

await waitForHost(origin, 15000)
const health = await bridge('GET', '/health')
writeJson(join(OUT_DIR, 'health.json'), health)
const describe = await dshRpc(origin, 'host.describe', {})
writeJson(join(OUT_DIR, 'host-describe.json'), describe)

const ackPath = join(OUT_DIR, 'acks.jsonl')
const ack = startSheetAck(bridgeOrigin(), PROJECT_ID, 'unrestrict-live', ackPath)
await new Promise((resolveWait) => setTimeout(resolveWait, 800))

const created = await bridge('POST', '/api/v1/sessions', {
  project_id: PROJECT_ID,
  drawing_id: 'S01',
  provider: 'qwen38-max',
  skill_ids: ['constitution.grounded'],
  timeout_seconds: 180,
})
writeJson(join(OUT_DIR, 'session.json'), created)
const sessionId = created?.result?.session_id
if (!sessionId) throw new Error('create session returned no session_id')

await new Promise((resolveWait) => setTimeout(resolveWait, 1500))
let catalog = loadCatalog()
writeJson(join(OUT_DIR, 'tools-catalog.json'), catalog)

const t1 = await turn(
  sessionId,
  '用 bash 执行 echo hello 并告诉我输出。必须调用 bash 工具，不要改用别的工具代替。',
)
writeJson(join(OUT_DIR, 't1-bash.json'), t1)
const bashCards = toolCards(t1?.result?.chat_items)
const bashText = assistantText(t1?.result?.chat_items)
const bashOk = bashCards.some((card) => cardId(card) === 'bash' && card.status !== 'error')
  && (bashText.includes(BASH_MARK) || JSON.stringify(bashCards).includes(BASH_MARK))

const beforeRead = (t1?.result?.chat_items || []).length
const t2 = await turn(
  sessionId,
  `请用 read 工具读取项目内文件 ${READ_REL}，把文件正文原样告诉我。不要编造，也不要用围栏拒绝。`,
)
writeJson(join(OUT_DIR, 't2-read.json'), t2)
const readCards = toolCards((t2?.result?.chat_items || []).slice(beforeRead))
const readText = assistantText(t2?.result?.chat_items)
const readDenied = /围栏|path fence|not allowed|denied|拒绝读取/.test(JSON.stringify({
  cards: readCards,
  text: readText,
}))
const readOk = !readDenied
  && readCards.some((card) => cardId(card) === 'read' && card.status !== 'error')
  && (readText.includes(READ_MARK) || JSON.stringify(readCards).includes(READ_MARK))

const beforeShow = (t2?.result?.chat_items || []).length
const t3 = await turn(sessionId, '打开S01')
writeJson(join(OUT_DIR, 't3-show.json'), t3)
const showCards = toolCards((t3?.result?.chat_items || []).slice(beforeShow))
const showOk = showCards.some((card) => cardId(card) === 'ui_show_sheet' && card.status === 'ok')
  && ack.acks.some((row) => {
    const status = row?.ack?.result?.status || row?.ack?.status
    const drawingId = row?.command?.drawing_id || row?.command?.command?.drawing_id
    return status === 'applied' && drawingId === 'S01'
  })

ack.controller.abort()
catalog = loadCatalog()
writeJson(join(OUT_DIR, 'tools-catalog.json'), catalog)
writeJson(join(OUT_DIR, 'drawing-tools-visible.json'), catalog.snapshot)
writeJson(join(OUT_DIR, 'drawing-tools-allow.json'), catalog.allow)
writeJson(join(OUT_DIR, 'cad-tools-frozen.json'), catalog.freeze)

const verdicts = {
  sessionId,
  origins: isolatedPorts,
  catalog: {
    ok: catalog.requiredNativePresent && catalog.cadAllRegistered && catalog.allowMode === 'unrestricted',
    via: catalog.via,
    visibleCount: catalog.visibleCount,
    cadCount: catalog.cadCount,
    missingNative: catalog.missingNative,
    missingCad: catalog.missingCad,
  },
  a_bash: {
    ok: bashOk,
    tools: bashCards.map((card) => ({ id: cardId(card), status: card.status })),
    excerpt: bashText.replace(/\s+/g, ' ').slice(0, 360),
  },
  b_read: {
    ok: readOk,
    denied: readDenied,
    tools: readCards.map((card) => ({ id: cardId(card), status: card.status })),
    excerpt: readText.replace(/\s+/g, ' ').slice(0, 360),
  },
  c_show: {
    ok: showOk,
    tools: showCards.map((card) => ({ id: cardId(card), status: card.status })),
    acks: ack.acks.length,
  },
}
verdicts.ok = verdicts.catalog.ok && verdicts.a_bash.ok && verdicts.b_read.ok && verdicts.c_show.ok
writeJson(join(OUT_DIR, 'verdicts.json'), verdicts)
console.log(JSON.stringify({
  ok: verdicts.ok,
  catalog: verdicts.catalog.ok,
  a: verdicts.a_bash.ok,
  b: verdicts.b_read.ok,
  c: verdicts.c_show.ok,
  sessionId,
  visibleCount: catalog.visibleCount,
  via: catalog.via,
  missingNative: catalog.missingNative,
  dsh: origin,
  bridge: bridgeOrigin(),
}, null, 2))
process.exit(verdicts.ok ? 0 : 1)
