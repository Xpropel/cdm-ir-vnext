#!/usr/bin/env node
/**
 * R9 measurement: first-request prompt tokens after registering the full CAD set.
 * Does not print secrets.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dshRpc, waitForHost } from './rpc.mjs'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..', '..')
const RUNTIME_DIR = process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
const HOST_JSON = join(RUNTIME_DIR, 'dsh-host.json')
const LOG_PATH = join(RUNTIME_DIR, 'dsh-host.log')
const OUT_DIR = join(RUNTIME_DIR, 'p2-a')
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

function collectText(content) {
  if (!Array.isArray(content)) return ''
  return content
    .filter((part) => part && part.type === 'text' && typeof part.text === 'string')
    .map((part) => part.text)
    .join('')
}

function pickNumber(record, keys) {
  if (!record || typeof record !== 'object') return null
  for (const key of keys) {
    const value = record[key]
    if (typeof value === 'number' && Number.isFinite(value)) return value
  }
  return null
}

function collectUsage(events) {
  const hits = []
  for (const entry of events) {
    const event = entry?.event || entry
    const data = event?.data || {}
    const usage = data.usage || data.message?.usage || event?.usage
    if (usage && typeof usage === 'object') {
      hits.push({
        type: event?.type,
        inputTokens: pickNumber(usage, ['inputTokens', 'prompt_tokens', 'promptTokens', 'input_tokens']),
        outputTokens: pickNumber(usage, ['outputTokens', 'completion_tokens', 'completionTokens', 'output_tokens']),
        cachedTokens: pickNumber(usage.prompt_tokens_details || usage, [
          'cached_tokens', 'cacheReadTokens', 'prompt_cache_hit_tokens', 'cachedTokens',
        ]),
        rawKeys: Object.keys(usage),
      })
    }
  }
  return hits
}

function freezeInfo() {
  const path = join(RUNTIME_DIR, 'cad-tools-frozen.json')
  if (!existsSync(path)) return null
  try {
    return JSON.parse(readFileSync(path, 'utf8'))
  } catch {
    return null
  }
}

function logFreezeLine() {
  if (!existsSync(LOG_PATH)) return '(no dsh-host.log)'
  const match = readFileSync(LOG_PATH, 'utf8').match(/\[cad-tools\] frozen tools[^\n]+/)
  return match ? match[0] : '(cad-tools freeze line not in log)'
}

const origin = readOrigin()
await waitForHost(origin, 15000)
const describe = await dshRpc(origin, 'host.describe', {})
const models = await dshRpc(origin, 'llm.models', {})
const groups = models?.groups || []
const listed = groups.flatMap((group) => (group.models || []).map((model) => ({
  provider: group.id,
  id: model.id,
  name: model.name,
})))
const qwen = listed.find((row) => row.id === 'qwen3.8-max' || row.name === 'qwen3.8-max')

const created = await dshRpc(origin, 'session.create', { agentPreset: 'drawing' })
const sessionId = created.sessionId
if (qwen) {
  await dshRpc(origin, 'session.selectModel', {
    sessionId,
    provider: qwen.provider,
    model: qwen.id,
  })
}

const started = Date.now()
await dshRpc(origin, 'session.prompt', {
  sessionId,
  mode: 'queue',
  content: [{ type: 'text', text: '你能做什么' }],
})

let history = { events: [] }
let usageHits = []
let assistant = ''
const deadline = Date.now() + 180000
while (Date.now() < deadline) {
  history = await dshRpc(origin, 'session.history', { sessionId })
  const events = history?.events || []
  usageHits = collectUsage(events)
  for (const entry of events) {
    const event = entry?.event || entry
    if (event?.type === 'assistant/message') {
      const text = collectText(event.data?.message?.content)
      if (text !== '') assistant = text
    }
  }
  const ended = events.some((entry) => (entry?.event || entry)?.type === 'turn/end')
  if (ended && (usageHits.length > 0 || assistant !== '')) break
  await new Promise((resolve) => setTimeout(resolve, 2000))
}

const first = usageHits[0] || null
const freeze = freezeInfo()
const report = {
  origin,
  sessionId,
  elapsedMs: Date.now() - started,
  host: {
    version: describe?.version,
    provider: describe?.provider,
    model: describe?.model,
  },
  qwen38: qwen ? { provider: qwen.provider, id: qwen.id } : null,
  registeredCount: freeze?.count ?? null,
  forceConstitution: freeze?.forceConstitution ?? null,
  source: freeze?.source ?? null,
  firstRequest: {
    inputTokens: first?.inputTokens ?? null,
    outputTokens: first?.outputTokens ?? null,
    cachedTokens: first?.cachedTokens ?? null,
    usageHits: usageHits.length,
    usageKeys: first?.rawKeys ?? [],
  },
  freezeLog: logFreezeLine(),
  replyExcerpt: assistant.replace(/\s+/g, ' ').slice(0, 240),
}

mkdirSync(OUT_DIR, { recursive: true })
writeFileSync(join(OUT_DIR, 'token-pressure.json'), `${JSON.stringify(report, null, 2)}\n`)
console.log(JSON.stringify(report, null, 2))
