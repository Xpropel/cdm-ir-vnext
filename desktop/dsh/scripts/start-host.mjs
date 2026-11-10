#!/usr/bin/env node
import { spawn } from 'node:child_process'
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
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

function writeHostJson(pid) {
  mkdirSync(RUNTIME_DIR, { recursive: true })
  writeFileSync(HOST_JSON, `${JSON.stringify({
    host: HOST,
    port: PORT,
    origin: ORIGIN,
    pid,
    profile: 'cdm-drawing',
    dshHome: DSH_HOME,
  }, null, 2)}\n`)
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
    if (await hostDescribeOk(ORIGIN)) {
      let version = '?'
      try {
        const describe = await dshRpc(ORIGIN, 'host.describe', {})
        version = describe?.version || '?'
      } catch {
        /* already ok */
      }
      writeHostJson(Number(recorded.pid))
      console.log(`Cadh agent already up on ${ORIGIN} pid=${String(recorded.pid)} version=${version}`)
      return
    }
    await stop()
  }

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

  writeHostJson(child.pid)
  const describe = await waitForHost(ORIGIN)
  writeHostJson(child.pid)
  console.log(`Cadh agent ready ${ORIGIN} pid=${String(child.pid)} version=${describe?.version || '?'}`)
}

const mode = process.argv.includes('--stop') ? 'stop' : 'start'
if (mode === 'stop') {
  await stop()
  console.log('Cadh agent stopped')
} else {
  await start()
}
