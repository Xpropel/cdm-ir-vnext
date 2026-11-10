#!/usr/bin/env node
import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dshRpc, hostDescribeOk, waitForHost } from './rpc.mjs'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..', '..')
const PROFILE_SRC = join(REPO_ROOT, 'desktop', 'dsh', 'profile', 'cdm-drawing')
const CAD_TOOLS = join(REPO_ROOT, 'desktop', 'dsh', 'plugins', 'cad-tools', 'src', 'index.ts')
const CAD_PERSONA = join(REPO_ROOT, 'desktop', 'dsh', 'plugins', 'cad-persona', 'src', 'index.ts')
const WEB_EMBED = join(PROFILE_SRC, 'web-embed.ts')
const WEB_RUNTIME = join(PROFILE_SRC, 'web-runtime-stub.ts')
const VISIBLE = join(PROFILE_SRC, 'restrict-tools.ts')
const VENDOR = join(REPO_ROOT, 'third_party', 'deepseek-harness')
const RUNTIME_DIR = process.env.CADH_RUNTIME_DIR || process.env.CDM_IR_RUNTIME_DIR || join(REPO_ROOT, '.runtime')
const HOST_JSON = join(RUNTIME_DIR, 'dsh-host.json')
const PORT = Number(process.env.CADH_AGENT_PORT || process.env.DSH_HOST_PORT || 13080)
const HOST = '127.0.0.1'
const ORIGIN = `http://${HOST}:${String(PORT)}`
const DSH_HOME = process.env.CADH_AGENT_HOME || process.env.DSH_HOME || join(homedir(), '.cdm-ir', 'dsh')

// The host freezes its CAD tools, schemas, visibility and persona from these at boot.
const REGISTRATION_INPUTS = [
  process.env.CDM_CAPABILITIES_DUMP || '',
  join(REPO_ROOT, 'desktop', 'dsh', 'fixtures', 'capabilities.dump.json'),
  join(REPO_ROOT, 'cdm_ir', 'skills', 'specs', 'constitution.grounded.json'),
  join(REPO_ROOT, 'desktop', 'dsh', 'plugins', 'cad-tools', 'src'),
  join(REPO_ROOT, 'desktop', 'dsh', 'plugins', 'cad-persona', 'src'),
  PROFILE_SRC,
].filter((path) => path !== '')
const RESTART_HINT = 'restart: node desktop/dsh/scripts/start-host.mjs --stop, then start Cadh again (or set CADH_AGENT_RESTART_STALE=1)'

const QWEN_PROVIDERS = [
  { id: 'qwen38-max', displayName: 'Qwen 3.8 Max (DashScope)', model: 'qwen3.8-max', contextWindow: 262144, maxTokens: 8192, apiKeyEnv: 'DASHSCOPE_API_KEY', baseURL: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  { id: 'qwen-flash', displayName: 'Qwen Flash (DashScope)', model: 'qwen-flash', contextWindow: 131072, maxTokens: 8192, apiKeyEnv: 'DASHSCOPE_API_KEY', baseURL: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  { id: 'qwen-plus', displayName: 'Qwen Plus (DashScope)', model: 'qwen-plus', contextWindow: 131072, maxTokens: 8192, apiKeyEnv: 'DASHSCOPE_API_KEY', baseURL: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  { id: 'qwen-turbo', displayName: 'Qwen Turbo (DashScope)', model: 'qwen-turbo', contextWindow: 131072, maxTokens: 8192, apiKeyEnv: 'DASHSCOPE_API_KEY', baseURL: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
]

// DeepSeek 官方 OpenAI 兼容端点：模型 id "deepseek-flash" 即 DeepSeek-V4.1-Flash。
const DEEPSEEK_PROVIDERS = [
  { id: 'deepseek-v4-flash', displayName: 'DeepSeek V4.1 Flash', model: 'deepseek-flash', contextWindow: 1048576, maxTokens: 32768, apiKeyEnv: 'DEEPSEEK_API_KEY', baseURL: 'https://api.deepseek.com' },
]

const LLM_PROVIDERS = [...QWEN_PROVIDERS, ...DEEPSEEK_PROVIDERS]

function providerYaml(item) {
  return `    ${item.id}:
      displayName: ${item.displayName}
      apiKeyEnv: ${item.apiKeyEnv}
      api: openai-completions
      baseURL: ${item.baseURL}
      models:
        - id: ${item.model}
          name: ${item.model}
          contextWindow: ${item.contextWindow}
          maxTokens: ${item.maxTokens}
`
}

const SETTINGS_BLOCK = `llm-pi-ai:
  providers:
${LLM_PROVIDERS.map(providerYaml).join('')}`

const THEME_BLOCK = `ui-theme:
  preference: dark
`

const AGENT_LOOP_BLOCK = `agent-loop:
  maxParallelToolCalls: 4
`

function substitute(text) {
  return text
    .replaceAll('__CDM_WEB_EMBED__', WEB_EMBED)
    .replaceAll('__CDM_WEB_RUNTIME__', WEB_RUNTIME)
    .replaceAll('__CAD_TOOLS_ENTRY__', CAD_TOOLS)
    .replaceAll('__CAD_PERSONA_ENTRY__', CAD_PERSONA)
    .replaceAll('__RESTRICT_TOOLS_ENTRY__', VISIBLE)
}

function writeFile(path, contents) {
  mkdirSync(dirname(path), { recursive: true })
  writeFileSync(path, contents)
}

function syncProfile() {
  const dest = join(DSH_HOME, 'profiles', 'cdm-drawing')
  mkdirSync(dest, { recursive: true })
  writeFile(join(dest, 'package.json'), readFileSync(join(PROFILE_SRC, 'package.json'), 'utf8'))
  writeFile(join(dest, 'pnpm-workspace.yaml'), readFileSync(join(PROFILE_SRC, 'pnpm-workspace.yaml'), 'utf8'))
  writeFile(join(dest, 'cordis.patch.yml'), substitute(readFileSync(join(PROFILE_SRC, 'cordis.patch.yml'), 'utf8')))
  for (const presetId of ['drawing', 'drawing-axis']) {
    const presetDest = join(DSH_HOME, '.agent-presets', presetId)
    mkdirSync(presetDest, { recursive: true })
    writeFile(join(presetDest, 'preset.yml'), readFileSync(join(PROFILE_SRC, 'agent-presets', presetId, 'preset.yml'), 'utf8'))
    writeFile(
      join(presetDest, 'agent.cordis.yml'),
      substitute(readFileSync(join(PROFILE_SRC, 'agent-presets', presetId, 'agent.cordis.yml'), 'utf8')),
    )
  }
  return dest
}

function ensureSettings() {
  const path = join(DSH_HOME, 'settings.yaml')
  mkdirSync(DSH_HOME, { recursive: true })
  if (!existsSync(path)) {
    writeFileSync(path, `${SETTINGS_BLOCK}\n${THEME_BLOCK}\n${AGENT_LOOP_BLOCK}`)
    chmodSync(path, 0o600)
    return
  }
  const current = readFileSync(path, 'utf8')
  let next = current
  if (!next.includes('llm-pi-ai:')) {
    next = `${next.trimEnd()}\n\n${SETTINGS_BLOCK}`
  } else {
    for (const item of LLM_PROVIDERS) {
      if (!next.includes(`${item.id}:`)) {
        next = next.replace('  providers:\n', `  providers:\n${providerYaml(item)}`)
      }
    }
  }
  if (!next.includes('ui-theme:')) {
    next = `${next.trimEnd()}\n\n${THEME_BLOCK}`
  }
  if (!next.includes('agent-loop:')) {
    next = `${next.trimEnd()}\n\n${AGENT_LOOP_BLOCK}`
  }
  if (next !== current) writeFileSync(path, next)
}

function credentialKey(slot, envName) {
  if (typeof process.env[envName] === 'string' && process.env[envName] !== '') {
    return process.env[envName]
  }
  const path = join(homedir(), '.cdm-ir', 'credentials.json')
  if (!existsSync(path)) return ''
  try {
    const data = JSON.parse(readFileSync(path, 'utf8'))
    const key = data?.keys?.[slot]
    return typeof key === 'string' ? key : ''
  } catch {
    return ''
  }
}

function pidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false
  try {
    process.kill(pid, 0)
    return true
  } catch {
    return false
  }
}

function readHostJson() {
  if (!existsSync(HOST_JSON)) return null
  try {
    return JSON.parse(readFileSync(HOST_JSON, 'utf8'))
  } catch {
    return null
  }
}

function writeHostJson(pid, { registration, startedAt } = {}) {
  mkdirSync(RUNTIME_DIR, { recursive: true })
  writeFileSync(HOST_JSON, `${JSON.stringify({
    host: HOST,
    port: PORT,
    origin: ORIGIN,
    pid,
    profile: 'cdm-drawing',
    dshHome: DSH_HOME,
    registration,
    startedAt,
  }, null, 2)}\n`)
}

function registrationFiles() {
  const files = []
  for (const path of REGISTRATION_INPUTS) {
    if (!existsSync(path)) continue
    if (!statSync(path).isDirectory()) {
      files.push(path)
      continue
    }
    for (const name of readdirSync(path, { recursive: true })) {
      const file = join(path, String(name))
      if (/(^|[/\\])node_modules([/\\]|$)|\.test\.[cm]?[jt]s$/.test(file)) continue
      if (statSync(file).isFile()) files.push(file)
    }
  }
  return [...new Set(files)].sort()
}

function registrationFingerprint() {
  const hash = createHash('sha256')
  for (const file of registrationFiles()) {
    hash.update(relative(REPO_ROOT, file)).update('\0').update(readFileSync(file)).update('\0')
  }
  return hash.digest('hex').slice(0, 16)
}

function staleRegistrationMessage(recorded) {
  const since = typeof recorded?.startedAt === 'string' ? ` (started ${recorded.startedAt})` : ''
  const why = typeof recorded?.registration === 'string'
    ? 'CAD tool / persona inputs changed after it booted'
    : 'it was started without a recorded registration'
  return `Cadh agent pid=${String(recorded?.pid)}${since} is stale: ${why}; `
    + 'new or changed CAD tools stay invisible to the model until it restarts'
}

function checkRegistration() {
  const recorded = readHostJson()
  if (!recorded || !pidAlive(Number(recorded.pid))) {
    console.log(`no running Cadh agent recorded in ${HOST_JSON}`)
    return 0
  }
  if (recorded.registration === registrationFingerprint()) {
    console.log(`Cadh agent pid=${String(recorded.pid)} registration current (${recorded.registration})`)
    return 0
  }
  console.log(staleRegistrationMessage(recorded))
  return 3
}

async function stop() {
  const recorded = readHostJson()
  const pid = Number(recorded?.pid)
  if (pidAlive(pid)) {
    try { process.kill(pid, 'SIGTERM') } catch { /* already gone */ }
    const deadline = Date.now() + 8000
    while (Date.now() < deadline && pidAlive(pid)) {
      await new Promise((resolve) => setTimeout(resolve, 200))
    }
    if (pidAlive(pid)) {
      try { process.kill(pid, 'SIGKILL') } catch { /* ignore */ }
    }
  }
  if (existsSync(HOST_JSON)) rmSync(HOST_JSON)
}

function findDshBin() {
  const tsx = join(VENDOR, 'node_modules', 'tsx', 'dist', 'cli.mjs')
  const bin = join(VENDOR, 'apps', 'cli', 'src', 'bin.ts')
  if (!existsSync(bin)) {
    throw new Error(`dsh CLI missing at ${bin}`)
  }
  return { bin, importLoader: existsSync(join(VENDOR, 'node_modules', 'tsx', 'dist', 'esm', 'index.mjs')) }
}

async function start() {
  if (!existsSync(join(VENDOR, 'package.json'))) {
    throw new Error(`vendor missing: ${VENDOR}`)
  }
  if (!existsSync(join(VENDOR, 'node_modules'))) {
    throw new Error('third_party/deepseek-harness/node_modules missing; run pnpm install there')
  }
  const recorded = readHostJson()
  if (recorded && pidAlive(Number(recorded.pid))) {
    const current = recorded.registration === registrationFingerprint()
    const restart = !current && process.env.CADH_AGENT_RESTART_STALE === '1'
    if (!restart && await hostDescribeOk(ORIGIN)) {
      let version = '?'
      try {
        const describe = await dshRpc(ORIGIN, 'host.describe', {})
        version = describe?.version || '?'
      } catch {
        /* already ok */
      }
      writeHostJson(Number(recorded.pid), recorded)
      console.log(`Cadh agent already up on ${ORIGIN} pid=${String(recorded.pid)} version=${version}`)
      if (!current) console.warn(`WARNING: ${staleRegistrationMessage(recorded)}\n  ${RESTART_HINT}`)
      return
    }
    if (restart) console.log(`${staleRegistrationMessage(recorded)}; restarting (CADH_AGENT_RESTART_STALE=1)`)
    await stop()
  }

  const registration = { registration: registrationFingerprint(), startedAt: new Date().toISOString() }
  syncProfile()
  ensureSettings()
  const dashscope = credentialKey('dashscope', 'DASHSCOPE_API_KEY')
  const deepseek = credentialKey('deepseek', 'DEEPSEEK_API_KEY')
  const { bin } = findDshBin()
  mkdirSync(join(DSH_HOME, 'profiles'), { recursive: true })
  mkdirSync(RUNTIME_DIR, { recursive: true })

  const env = {
    ...process.env,
    CADH_AGENT_HOME: DSH_HOME,
    CADH_AGENT_PORT: String(PORT),
    CADH_RUNTIME_DIR: RUNTIME_DIR,
    DSH_HOME,
    DSH_HOST_PORT: String(PORT),
    DSH_TELEMETRY_DISABLED: process.env.DSH_TELEMETRY_DISABLED || '1',
    CDM_IR_RUNTIME_DIR: RUNTIME_DIR,
  }
  if (dashscope !== '') env.DASHSCOPE_API_KEY = dashscope
  if (deepseek !== '') env.DEEPSEEK_API_KEY = deepseek

  const child = spawn(process.execPath, ['--import', 'tsx/esm', bin, '--profile', 'cdm-drawing', '--port', String(PORT), '--host', HOST], {
    cwd: VENDOR,
    env,
    detached: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  child.unref()
  const logPath = join(RUNTIME_DIR, 'dsh-host.log')
  const log = (chunk, stream) => {
    writeFileSync(logPath, `[${stream}] ${chunk}`, { flag: 'a' })
    if (stream === 'stderr' || String(chunk).includes('cad-tools') || String(chunk).includes('dsh')) {
      process.stderr.write(chunk)
    }
  }
  child.stdout?.on('data', (chunk) => log(chunk, 'stdout'))
  child.stderr?.on('data', (chunk) => log(chunk, 'stderr'))
  child.on('exit', (code, signal) => {
    writeFileSync(logPath, `[exit] code=${String(code)} signal=${String(signal)}\n`, { flag: 'a' })
  })

  writeHostJson(child.pid, registration)
  const describe = await waitForHost(ORIGIN)
  writeHostJson(child.pid, registration)
  console.log(`Cadh agent ready ${ORIGIN} pid=${String(child.pid)} version=${describe?.version || '?'} registration=${registration.registration}`)
}

if (process.argv.includes('--stop')) {
  await stop()
  console.log('Cadh agent stopped')
} else if (process.argv.includes('--check-registration')) {
  process.exitCode = checkRegistration()
} else {
  await start()
}
