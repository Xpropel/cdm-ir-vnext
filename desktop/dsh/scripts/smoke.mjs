#!/usr/bin/env node
import { spawn } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dshRpc, waitForHost } from './rpc.mjs'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..', '..')
const RUNTIME_DIR = process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
const HOST_JSON = join(RUNTIME_DIR, 'dsh-host.json')
const LOG_PATH = join(RUNTIME_DIR, 'dsh-host.log')
const PORT = Number(process.env.DSH_HOST_PORT || 13080)
const ORIGIN = `http://127.0.0.1:${String(PORT)}`

function readOrigin() {
  if (!existsSync(HOST_JSON)) return ORIGIN
  try {
    const parsed = JSON.parse(readFileSync(HOST_JSON, 'utf8'))
    return typeof parsed.origin === 'string' ? parsed.origin : ORIGIN
  } catch {
    return ORIGIN
  }
}

async function ensureHost() {
  const origin = readOrigin()
  try {
    await waitForHost(origin, 4000)
    return origin
  } catch {
    await new Promise((resolve, reject) => {
      const child = spawn(process.execPath, [join(SCRIPT_DIR, 'start-host.mjs')], {
        cwd: SCRIPT_DIR,
        stdio: 'inherit',
      })
      child.on('exit', (code) => {
        if (code === 0) resolve()
        else reject(new Error(`start-host exited ${String(code)}`))
      })
    })
    return readOrigin()
  }
}

function collectText(content) {
  if (!Array.isArray(content)) return ''
  return content
    .filter((part) => part && part.type === 'text' && typeof part.text === 'string')
    .map((part) => part.text)
    .join('')
}

function extractAssistant(events) {
  const texts = []
  for (const entry of events) {
    const event = entry?.event || entry
    if (event?.type === 'assistant/message') {
      const text = collectText(event.data?.message?.content)
      if (text !== '') texts.push(text)
    }
    if (event?.type === 'assistant/chunk') {
      const text = collectText(event.data?.content || event.data?.delta || [])
      if (text !== '') texts.push(text)
    }
  }
  return texts.join('')
}

async function waitForReply(origin, sessionId, timeoutMs = 120000) {
  const started = Date.now()
  let last = ''
  while (Date.now() - started < timeoutMs) {
    const history = await dshRpc(origin, 'session.history', { sessionId })
    const events = history?.events || []
    const text = extractAssistant(events)
    const ended = events.some((entry) => (entry?.event || entry)?.type === 'turn/end')
    if (ended && text !== '') return { text, events }
    if (text !== '') last = text
    await new Promise((resolve) => setTimeout(resolve, 1500))
  }
  if (last !== '') return { text: last, events: [] }
  throw new Error('timed out waiting for assistant prose')
}

function toolEvidence() {
  if (!existsSync(LOG_PATH)) return '(no dsh-host.log yet)'
  const log = readFileSync(LOG_PATH, 'utf8')
  const match = log.match(/\[cad-tools\] frozen tools: [^\n]+/)
  return match ? match[0] : '(cad-tools freeze line not in log)'
}

const origin = await ensureHost()
const describe = await dshRpc(origin, 'host.describe', {})
const models = await dshRpc(origin, 'llm.models', {})
const groups = models?.groups || []
const qwen = groups.flatMap((group) => (group.models || []).map((model) => ({
  provider: group.id,
  id: model.id,
  name: model.name,
})))
const qwenHit = qwen.find((row) => row.id === 'qwen3.8-max' || row.name === 'qwen3.8-max')

const created = await dshRpc(origin, 'session.create', {})
const sessionId = created.sessionId
if (qwenHit) {
  await dshRpc(origin, 'session.selectModel', {
    sessionId,
    provider: qwenHit.provider,
    model: qwenHit.id,
  })
} else {
  console.warn('llm.models did not list qwen3.8-max; prompt will use host default')
}

await dshRpc(origin, 'session.prompt', {
  sessionId,
  mode: 'queue',
  content: [{ type: 'text', text: '你是谁' }],
})

const reply = await waitForReply(origin, sessionId)
const excerpt = reply.text.replace(/\s+/g, ' ').slice(0, 400)

console.log(JSON.stringify({
  origin,
  host: {
    version: describe?.version,
    cwd: describe?.cwd,
    provider: describe?.provider,
    model: describe?.model,
  },
  qwen38: qwenHit || null,
  modelIds: qwen.map((row) => `${row.provider}/${row.id}`),
  sessionId,
  tools: toolEvidence(),
  replyExcerpt: excerpt,
}, null, 2))
