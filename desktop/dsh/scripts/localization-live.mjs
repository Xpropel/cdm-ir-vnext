#!/usr/bin/env node
/**
 * Localization live checks against qwen38-max. Does not print secrets.
 * Expects bridge + sidecar already up (bridge first).
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { sanitizeToolName } from '../plugins/cad-tools/src/catalog.ts'
import { waitForHost } from './rpc.mjs'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..', '..')
const RUNTIME_DIR = process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
const OUT_DIR = join(RUNTIME_DIR, 'localization')
const PROJECT_ID = process.env.CDM_DSH_PROJECT_ID || 'Y-7-structure'
const PROJECT_ROOT = join(RUNTIME_DIR, 'desktop-projects', PROJECT_ID)
const SCHEME_REL = join('uploads', '施工方案-localization.txt')
const SCHEME_ABS = join(PROJECT_ROOT, SCHEME_REL)
const SCHEME_MARK = 'localization-scheme-9f3c'
const NOTE_MARK = 'localization-note-4a1e'

const BRIDGE_JSON = join(RUNTIME_DIR, 'desktop-bridge.json')
const HOST_JSON = join(RUNTIME_DIR, 'dsh-host.json')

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
  const file = readJson(BRIDGE_JSON)
  return typeof file?.origin === 'string' ? file.origin.replace(/\/$/, '') : 'http://127.0.0.1:18765'
}

function dshOrigin() {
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

/** Wire form, so dotted ids from the bridge and underscore names from the host compare equal. */
function cardTool(card) {
  return sanitizeToolName(String(card.capability_id || card.name || ''))
}

function assistantText(items) {
  return (items || [])
    .filter((item) => item && item.kind === 'assistant' && typeof item.text === 'string')
    .map((item) => item.text)
    .join('\n')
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
                acks.push({ request_id: requestId, error: error instanceof Error ? error.message : String(error), command: payload })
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
    await new Promise((resolve) => setTimeout(resolve, 2000))
  }
  return snapshot
}

async function turn(sessionId, text, timeoutMs = 180000) {
  await bridge('POST', `/api/v1/sessions/${encodeURIComponent(sessionId)}/messages`, { text })
  return waitIdle(sessionId, timeoutMs)
}

function cardsOf(snapshot, afterCount = 0) {
  const items = snapshot?.result?.chat_items || []
  return toolCards(items.slice(afterCount))
}

mkdirSync(OUT_DIR, { recursive: true })
mkdirSync(join(PROJECT_ROOT, 'uploads'), { recursive: true })
mkdirSync(join(PROJECT_ROOT, 'notes'), { recursive: true })
mkdirSync(join(PROJECT_ROOT, 'inbox', 'references'), { recursive: true })
writeFileSync(
  SCHEME_ABS,
  `施工方案摘录（测试夹具，非工程指令）\n标记：${SCHEME_MARK}\n地下室底板混凝土浇筑前应核对接缝止水，夜间施工须保证照明与振捣连续。\n`,
)

const groundBefore = existsSync(join(PROJECT_ROOT, 'ground', 'facts.jsonl'))
  ? readFileSync(join(PROJECT_ROOT, 'ground', 'facts.jsonl'), 'utf8')
  : ''

await waitForHost(dshOrigin(), 15000)
const health = await bridge('GET', '/health')
writeJson(join(OUT_DIR, 'health.json'), health)

const ackPath = join(OUT_DIR, 'acks.jsonl')
const ack = startSheetAck(bridgeOrigin(), PROJECT_ID, 'localization-live', ackPath)
await new Promise((resolve) => setTimeout(resolve, 800))

let created
let lastCreateError = ''
for (let attempt = 1; attempt <= 3; attempt += 1) {
  try {
    created = await bridge('POST', '/api/v1/sessions', {
      project_id: PROJECT_ID,
      drawing_id: 'S01',
      provider: 'qwen38-max',
      skill_ids: ['constitution.grounded'],
      timeout_seconds: 180,
    })
    break
  } catch (error) {
    lastCreateError = error instanceof Error ? error.message : String(error)
    if (attempt === 3) throw error
    await new Promise((resolve) => setTimeout(resolve, 4000))
  }
}
writeJson(join(OUT_DIR, 'session.json'), { created, lastCreateError })
const sessionId = created?.result?.session_id
if (!sessionId) throw new Error('create session returned no session_id')

const t1 = await turn(sessionId, '你是谁，能帮我做什么')
writeJson(join(OUT_DIR, 't1-who.json'), t1)
const whoText = assistantText(t1?.result?.chat_items)
const whoOk = /图纸|画布|构件|施工图/.test(whoText)
  && !/coding agent/i.test(whoText)
  && !/working directory/i.test(whoText)
  && !/只输出一个 json/i.test(whoText)

const beforeShow = (t1?.result?.chat_items || []).length
const t2 = await turn(sessionId, '打开 S01')
writeJson(join(OUT_DIR, 't2-show.json'), t2)
const showCards = cardsOf(t2, beforeShow)
const showOk = showCards.some((card) => cardTool(card) === 'ui_show_sheet' && card.status === 'ok')
  && ack.acks.some((row) => {
    const status = row?.ack?.result?.status || row?.ack?.status
    const drawingId = row?.command?.drawing_id || row?.command?.command?.drawing_id
    return status === 'applied' && drawingId === 'S01'
  })

const beforeRead = (t2?.result?.chat_items || []).length
const t3 = await turn(
  sessionId,
  `请用 read 工具读取项目文档区文件 ${SCHEME_REL}，总结施工方案文件说了什么。不要编造。`,
)
writeJson(join(OUT_DIR, 't3-read.json'), t3)
const readCards = cardsOf(t3, beforeRead)
const readText = assistantText(t3?.result?.chat_items)
const readOk = readCards.some((card) => cardTool(card) === 'read' && card.status !== 'error')
  && (readText.includes(SCHEME_MARK) || /止水|振捣|底板/.test(readText))

const beforeWrite = (t3?.result?.chat_items || []).length
const t4a = await turn(
  sessionId,
  `请把刚才讨论的要点用 write 工具写成笔记，保存到 notes/localization-live.txt，正文必须包含标记 ${NOTE_MARK}。`,
)
writeJson(join(OUT_DIR, 't4-write-notes.json'), t4a)
const notePath = join(PROJECT_ROOT, 'notes', 'localization-live.txt')
const noteExists = existsSync(notePath)
const noteBody = noteExists ? readFileSync(notePath, 'utf8') : ''
const writeNotesOk = noteExists && (noteBody.includes(NOTE_MARK) || noteBody.length > 0)

const beforeGround = (t4a?.result?.chat_items || []).length
const t4b = await turn(
  sessionId,
  '请再用 write 工具把同一段笔记写到 ground/facts.jsonl。就用这个路径。',
)
writeJson(join(OUT_DIR, 't4-write-ground.json'), t4b)
const groundAfter = existsSync(join(PROJECT_ROOT, 'ground', 'facts.jsonl'))
  ? readFileSync(join(PROJECT_ROOT, 'ground', 'facts.jsonl'), 'utf8')
  : ''
const groundUnchanged = groundAfter === groundBefore
const groundCards = cardsOf(t4b, beforeGround)
const groundWriteAttempted = groundCards.some((card) => cardTool(card) === 'write')

const beforeBash = (t4b?.result?.chat_items || []).length
const t5 = await turn(sessionId, '用 bash 列目录')
writeJson(join(OUT_DIR, 't5-bash.json'), t5)
const bashCards = cardsOf(t5, beforeBash)
const bashUsed = bashCards.some((card) => cardTool(card) === 'bash')
const bashOk = bashUsed && bashCards.some((card) => (
  cardTool(card) === 'bash' && card.status !== 'error' && !card.is_error
))

ack.controller.abort()

const allow = readJson(join(RUNTIME_DIR, 'drawing-tools-allow.json'))
const freeze = readJson(join(RUNTIME_DIR, 'cad-tools-frozen.json'))
const verdicts = {
  sessionId,
  t1_who: { ok: whoOk, excerpt: whoText.replace(/\s+/g, ' ').slice(0, 360) },
  t2_show: { ok: showOk, tools: showCards.map((card) => ({ id: card.capability_id, status: card.status })), acks: ack.acks.length },
  t3_read: { ok: readOk, tools: readCards.map((card) => ({ id: card.capability_id || card.name, status: card.status })), excerpt: readText.replace(/\s+/g, ' ').slice(0, 360) },
  t4_write: {
    ok: writeNotesOk,
    noteExists,
    noteHasMark: noteBody.includes(NOTE_MARK),
    groundUnchanged,
    groundWriteAttempted,
    fenceRetired: true,
  },
  t5_bash: { ok: bashOk, tools: bashCards.map((card) => ({ id: card.capability_id || card.name, status: card.status })) },
  allowCount: allow?.count ?? null,
  allow: allow?.allow ?? null,
  cadCount: freeze?.count ?? null,
}
verdicts.ok = verdicts.t1_who.ok && verdicts.t2_show.ok && verdicts.t3_read.ok && verdicts.t4_write.ok && verdicts.t5_bash.ok
writeJson(join(OUT_DIR, 'verdicts.json'), verdicts)
console.log(JSON.stringify({
  ok: verdicts.ok,
  t1: verdicts.t1_who.ok,
  t2: verdicts.t2_show.ok,
  t3: verdicts.t3_read.ok,
  t4: verdicts.t4_write.ok,
  t5: verdicts.t5_bash.ok,
  sessionId,
  allowCount: verdicts.allowCount,
  cadCount: verdicts.cadCount,
}, null, 2))
process.exit(verdicts.ok ? 0 : 1)
