#!/usr/bin/env node
/**
 * Phase-2 smoke: real sidecar + real bridge, qwen38-max opens 屋面板配筋.
 * Expects ui.catalog.sheets then ui.show_sheet (S02). Does not print secrets.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { sanitizeToolName } from '../plugins/cad-tools/src/catalog.ts'
import { waitForHost } from './rpc.mjs'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..', '..')
const RUNTIME_DIR = process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
const OUT_DIR = join(RUNTIME_DIR, 'p2-a')
const HOST_JSON = join(RUNTIME_DIR, 'dsh-host.json')
const BRIDGE_JSON = join(RUNTIME_DIR, 'desktop-bridge.json')
const PORT = Number(process.env.DSH_HOST_PORT || 13080)
const DSH_ORIGIN = `http://127.0.0.1:${String(PORT)}`

function readJson(path) {
  if (!existsSync(path)) return null
  try {
    return JSON.parse(readFileSync(path, 'utf8'))
  } catch {
    return null
  }
}

function bridgeOrigin() {
  const file = readJson(BRIDGE_JSON)
  return typeof file?.origin === 'string' ? file.origin.replace(/\/$/, '') : 'http://127.0.0.1:18765'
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

function freezeInfo() {
  return readJson(join(RUNTIME_DIR, 'cad-tools-frozen.json'))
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

mkdirSync(OUT_DIR, { recursive: true })

const dshOrigin = typeof readJson(HOST_JSON)?.origin === 'string' ? readJson(HOST_JSON).origin : DSH_ORIGIN
await waitForHost(dshOrigin, 15000)

const health = await bridge('GET', '/health')
const kernel = health?.result?.agent_kernel || health?.result?.kernel
if (kernel !== 'dsh') {
  const report = { ok: false, status: 'kernel-not-dsh', kernel, health: health?.result }
  writeFileSync(join(OUT_DIR, 'smoke.json'), `${JSON.stringify(report, null, 2)}\n`)
  console.log(JSON.stringify(report, null, 2))
  process.exit(2)
}

const ackPath = join(OUT_DIR, 'acks.jsonl')
const ack = startSheetAck(bridgeOrigin(), 'Y-7-structure', 'p2-a-smoke', ackPath)
await new Promise((resolve) => setTimeout(resolve, 800))

const created = await bridge('POST', '/api/v1/sessions', {
  project_id: 'Y-7-structure',
  drawing_id: 'S01',
  provider: 'qwen38-max',
  skill_ids: ['constitution.grounded'],
  timeout_seconds: 180,
})
const sessionId = created?.result?.session_id
if (!sessionId) {
  throw new Error('create session returned no session_id')
}

await bridge('POST', `/api/v1/sessions/${encodeURIComponent(sessionId)}/messages`, {
  text: '项目里有哪些图纸？打开屋面板配筋那页',
})

const deadline = Date.now() + 180000
let snapshot = null
while (Date.now() < deadline) {
  snapshot = await bridge('GET', `/api/v1/sessions/${encodeURIComponent(sessionId)}/events`)
  const result = snapshot?.result || {}
  const cards = toolCards(result.chat_items)
  const status = result.status
  const show = cards.find((card) => cardTool(card) === 'ui_show_sheet' && card.status === 'ok')
  const catalog = cards.find((card) => cardTool(card) === 'ui_catalog_sheets')
  if ((status === 'completed' || status === 'idle') && (show || catalog)) break
  if (status === 'completed' || status === 'idle') break
  await new Promise((resolve) => setTimeout(resolve, 2000))
}

const items = snapshot?.result?.chat_items || []
const cards = toolCards(items)
const catalog = cards.filter((card) => cardTool(card) === 'ui_catalog_sheets')
const show = cards.filter((card) => cardTool(card) === 'ui_show_sheet')
const freeze = freezeInfo()
const assistant = items.filter((item) => item.kind === 'assistant' && item.text).map((item) => item.text).join('\n')

ack.controller.abort()
const lastAck = ack.acks.at(-1)
const drawingId = lastAck?.command?.drawing_id || lastAck?.command?.command?.drawing_id || null

const ok = catalog.length > 0 && show.some((card) => card.status === 'ok') && (drawingId === 'S02' || /S02|屋面板/.test(assistant))
const report = {
  ok,
  sessionId,
  kernel,
  registeredCount: freeze?.count ?? null,
  source: freeze?.source ?? null,
  status: snapshot?.result?.status || null,
  tools: cards.map((card) => ({ id: card.capability_id, status: card.status })),
  catalogCalls: catalog.length,
  showSheetCalls: show.length,
  ackDrawingId: drawingId,
  replyExcerpt: String(assistant).replace(/\s+/g, ' ').slice(0, 280),
}

writeFileSync(join(OUT_DIR, 'smoke.json'), `${JSON.stringify(report, null, 2)}\n`)
console.log(JSON.stringify(report, null, 2))
process.exit(ok ? 0 : 1)
