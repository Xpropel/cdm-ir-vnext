#!/usr/bin/env node
import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  chmodSync,
  constants as fsConstants,
  copyFileSync,
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  realpathSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { createRequire } from 'node:module'
import { homedir } from 'node:os'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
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

// DeepSeek 官方 OpenAI 兼容端点：同时提供 DeepSeek V4.1 Flash（模型 id: deepseek-flash）
// 与 DeepSeek V4 Pro（模型 id: deepseek-v4-pro），思考档位严格对齐官方 GET /models 的
// effort.supported_levels（low / high / max）及关闭思考（off）。
export const DEEPSEEK_OFFICIAL_BASE_URL = 'https://api.deepseek.com'
export const DEEPSEEK_OFFICIAL_PROVIDERS = [
  {
    id: 'deepseek-v4-flash',
    displayName: 'DeepSeek V4.1 Flash',
    model: 'deepseek-flash',
    contextWindow: 1048576,
    maxTokens: 131072,
    input: ['text', 'image'],
    reasoning: 'high',
    reasoningEfforts: { off: null, low: 'low', high: 'high', max: 'max' },
    apiKeyEnv: 'DEEPSEEK_API_KEY',
    baseURL: DEEPSEEK_OFFICIAL_BASE_URL,
  },
  {
    id: 'deepseek-v4-pro',
    displayName: 'DeepSeek V4 Pro',
    model: 'deepseek-v4-pro',
    contextWindow: 1048576,
    maxTokens: 131072,
    input: ['text'],
    reasoning: 'high',
    reasoningEfforts: { off: null, low: 'low', high: 'high', max: 'max' },
    apiKeyEnv: 'DEEPSEEK_API_KEY',
    baseURL: DEEPSEEK_OFFICIAL_BASE_URL,
  },
]
const DEEPSEEK_PROVIDERS = DEEPSEEK_OFFICIAL_PROVIDERS

// 阿里云百炼（DashScope OpenAI 兼容端点），与官方端点并存以便随时对比切换。
export const BAILIAN_BASE_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
export const BAILIAN_PROVIDERS = [
  {
    id: 'bailian-deepseek',
    displayName: 'DeepSeek V4.1 Flash',
    model: 'deepseek-v4.1-flash',
    contextWindow: 1048576,
    maxTokens: 131072,
    apiKeyEnv: 'DASHSCOPE_API_KEY',
    baseURL: BAILIAN_BASE_URL,
  },
  {
    id: 'bailian-qwen',
    displayName: 'Qwen4 Max',
    model: 'qwen4-max',
    contextWindow: 262144,
    maxTokens: 32768,
    apiKeyEnv: 'DASHSCOPE_API_KEY',
    baseURL: BAILIAN_BASE_URL,
  },
]
export const MANAGED_CHAT_PROVIDERS = [...DEEPSEEK_OFFICIAL_PROVIDERS, ...BAILIAN_PROVIDERS]
export const DEFAULT_CHAT_MODEL = { provider: 'deepseek-v4-flash', model: 'deepseek-flash' }
const LEGACY_MANAGED_PROVIDER_IDS = ['qwen38-max', 'qwen-flash', 'qwen-plus', 'qwen-turbo']

const LLM_PROVIDERS = [...QWEN_PROVIDERS, ...DEEPSEEK_PROVIDERS]

function providerSection(item) {
  return {
    displayName: item.displayName,
    apiKeyEnv: item.apiKeyEnv,
    api: 'openai-completions',
    baseURL: item.baseURL,
    ...item.reasoning === undefined ? {} : { reasoning: item.reasoning },
    models: [{
      id: item.model,
      name: item.model,
      contextWindow: item.contextWindow,
      maxTokens: item.maxTokens,
      ...item.input === undefined ? {} : { input: [...item.input] },
      ...item.reasoningEfforts === undefined ? {} : { reasoningEfforts: { ...item.reasoningEfforts } },
    }],
  }
}

const MANAGED_SECTIONS = {
  'ui-theme': { preference: 'dark' },
  'agent-loop': { maxParallelToolCalls: 4 },
}

// 2026-11-10 的一次性迁移：老板定的 V4.1 Flash / 思考 max / 输出 128K。只改仍等于旧托管值的字段
// （HEAD 版本写的是 maxTokens 32768、显示名 "DeepSeek V4.1 Flash"、没有思考字段），并把 harness
// 记下的 pi-ai 默认路由迁到原生路由。做过一次就记进 SETTINGS_MIGRATIONS_FILE，此后用户在 pi-ai 路由
// 或更低强度上的选择不再被改写。
export const SETTINGS_MIGRATION_ID = '2026-11-10-deepseek-v41-flash-max'
export const SETTINGS_MIGRATIONS_FILE = '.cadh-settings-migrations.json'
const LEGACY_DEEPSEEK = {
  provider: 'deepseek-v4-flash',
  model: 'deepseek-flash',
  displayName: 'DeepSeek V4.1 Flash',
  maxTokens: 32768,
}
const NATIVE_DEFAULT_PROVIDER = 'deepseek-official'

let yamlModule
function yamlLib() {
  yamlModule ??= createRequire(join(VENDOR, 'packages', 'settings', 'settings-file', 'package.json'))('yaml')
  return yamlModule
}

function freshSettings() {
  return {
    'llm-pi-ai': { providers: Object.fromEntries(LLM_PROVIDERS.map((item) => [item.id, providerSection(item)])) },
    ...structuredClone(MANAGED_SECTIONS),
  }
}

// One bad indent cascades into a hundred parse errors; the first few locate it.
const SHOWN_YAML_ERRORS = 3

function describeYamlErrors(errors) {
  const shown = errors.slice(0, SHOWN_YAML_ERRORS).map((error) => {
    const at = error.linePos?.[0]
    return at === undefined ? error.code : `${error.code} 第 ${String(at.line)} 行第 ${String(at.col)} 列`
  })
  if (errors.length > shown.length) shown.push(`共 ${String(errors.length)} 处，后面的多是前面的连锁反应`)
  return shown.join('；')
}

/**
 * Plan the settings.yaml upgrade for one start. Pure: the caller owns the file, the lock and the marker.
 * @param {string | null} current - document text, or null when the file is missing.
 * @param {{ migrated?: boolean }} [options] - migrated: the one-time migration already ran in this home.
 * @returns {{ text: string, changed: boolean, fatal: boolean, problems: string[], edits: string[] }}
 */
export function migrateSettingsText(current, { migrated = false } = {}) {
  const YAML = yamlLib()
  if (current === null) {
    return { text: new YAML.Document(freshSettings()).toString(), changed: true, fatal: false, problems: [], edits: ['create'] }
  }
  const bom = current.startsWith('\uFEFF')
  const body = bom ? current.slice(1) : current
  const crlf = body.includes('\r\n')
  const doc = YAML.parseDocument(body, { prettyErrors: true })
  const unchanged = (problems, fatal) => ({ text: current, changed: false, fatal, problems, edits: [] })
  if (doc.errors.length > 0) {
    return unchanged([`settings.yaml 不是合法 YAML（${describeYamlErrors(doc.errors)}），未迁移、未改动；对话内核读它会启动失败，请修正或移走后重启`], true)
  }
  if (doc.contents !== null && !YAML.isMap(doc.contents)) {
    return unchanged(['settings.yaml 的根不是映射，未迁移、未改动；对话内核读它会启动失败，请修正或移走后重启'], true)
  }
  if (doc.contents === null) doc.contents = doc.createNode({})
  const root = doc.contents
  const problems = []
  const edits = []
  const isAbsent = (node) => node === undefined || (YAML.isScalar(node) && node.value === null)

  let providers
  let piAiAdded = false
  const piAi = root.get('llm-pi-ai', true)
  if (isAbsent(piAi)) {
    root.set('llm-pi-ai', doc.createNode({ providers: {} }))
    piAiAdded = true
    edits.push('llm-pi-ai')
  } else if (!YAML.isMap(piAi)) {
    problems.push('llm-pi-ai 不是映射，托管路由未补')
  }
  const section = root.get('llm-pi-ai', true)
  if (YAML.isMap(section)) {
    const found = section.get('providers', true)
    if (isAbsent(found)) {
      section.set('providers', doc.createNode({}))
      if (!piAiAdded) edits.push('llm-pi-ai.providers')
    } else if (!YAML.isMap(found)) {
      problems.push('llm-pi-ai.providers 不是映射，托管路由未补')
    }
    providers = YAML.isMap(section.get('providers', true)) ? section.get('providers', true) : undefined
  }
  const addedRoutes = new Set()
  for (const item of providers === undefined ? [] : LLM_PROVIDERS) {
    if (providers.has(item.id)) continue
    providers.set(item.id, doc.createNode(providerSection(item)))
    addedRoutes.add(item.id)
    edits.push(`llm-pi-ai.providers.${item.id}`)
  }
  for (const [name, value] of Object.entries(MANAGED_SECTIONS)) {
    if (root.has(name)) continue
    root.set(name, doc.createNode(value))
    edits.push(name)
  }

  if (!migrated) {
    const route = providers?.get(LEGACY_DEEPSEEK.provider, true)
    if (YAML.isMap(route) && !addedRoutes.has(LEGACY_DEEPSEEK.provider)) {
      const managed = DEEPSEEK_PROVIDERS[0]
      const prefix = `llm-pi-ai.providers.${LEGACY_DEEPSEEK.provider}`
      if (route.get('displayName') === LEGACY_DEEPSEEK.displayName) {
        route.set('displayName', managed.displayName)
        edits.push(`${prefix}.displayName`)
      }
      if (!route.has('reasoning')) {
        route.set('reasoning', managed.reasoning)
        edits.push(`${prefix}.reasoning`)
      }
      const models = route.get('models', true)
      for (const model of YAML.isSeq(models) ? models.items : []) {
        if (!YAML.isMap(model) || model.get('id') !== LEGACY_DEEPSEEK.model) continue
        if (model.get('maxTokens') === LEGACY_DEEPSEEK.maxTokens) {
          model.set('maxTokens', managed.maxTokens)
          edits.push(`${prefix}.models[${LEGACY_DEEPSEEK.model}].maxTokens`)
        }
        if (!model.has('reasoningEfforts')) {
          model.set('reasoningEfforts', doc.createNode({ ...managed.reasoningEfforts }))
          edits.push(`${prefix}.models[${LEGACY_DEEPSEEK.model}].reasoningEfforts`)
        }
      }
    }
    // pi-ai 路由不执行 max_tokens；用户显式写过的 reasoningEffort 原样保留。
    const selected = root.get('agent-default-model', true)
    if (YAML.isMap(selected)
      && selected.get('provider') === LEGACY_DEEPSEEK.provider
      && selected.get('model') === LEGACY_DEEPSEEK.model) {
      selected.set('provider', NATIVE_DEFAULT_PROVIDER)
      edits.push('agent-default-model.provider')
    }
  }

  if (edits.length === 0) return { text: current, changed: false, fatal: false, problems, edits }
  let text = doc.toString()
  if (crlf) text = text.replace(/\r?\n/g, '\r\n')
  if (bom) text = `\uFEFF${text}`
  return { text, changed: text !== current, fatal: false, problems, edits }
}

/**
 * 2026-11-25：把 settings.yaml 收敛到百炼的两个托管模型。
 * 每次启动都幂等执行：旧的 ensureSettings 仍会补回历史托管路由，这一步再把它们清掉并统一默认模型。
 * @param {string | null} current
 * @returns {{ text: string, changed: boolean, fatal: boolean, problems: string[], edits: string[] }}
 */
export function migrateBailianSettingsText(current) {
  const YAML = yamlLib()
  if (current === null) {
    const text = new YAML.Document(freshSettings()).toString()
    const result = migrateBailianSettingsText(text)
    return { ...result, changed: true, edits: ['create', ...result.edits] }
  }
  const bom = current.startsWith('\uFEFF')
  const body = bom ? current.slice(1) : current
  const crlf = body.includes('\r\n')
  const doc = YAML.parseDocument(body, { prettyErrors: true })
  const unchanged = (problems, fatal) => ({ text: current, changed: false, fatal, problems, edits: [] })
  if (doc.errors.length > 0) return unchanged([`settings.yaml 不是合法 YAML（${describeYamlErrors(doc.errors)}），百炼模型配置未应用`], true)
  if (doc.contents !== null && !YAML.isMap(doc.contents)) return unchanged(['settings.yaml 的根不是映射，百炼模型配置未应用'], true)
  if (doc.contents === null) doc.contents = doc.createNode({})
  const root = doc.contents
  const problems = []
  const edits = []
  const isAbsent = (node) => node === undefined || (YAML.isScalar(node) && node.value === null)
  let providers
  const piAi = root.get('llm-pi-ai', true)
  if (isAbsent(piAi)) {
    root.set('llm-pi-ai', doc.createNode({ providers: {} }))
    edits.push('llm-pi-ai')
  } else if (!YAML.isMap(piAi)) {
    problems.push('llm-pi-ai 不是映射，百炼模型路由未补')
  }
  const section = root.get('llm-pi-ai', true)
  if (YAML.isMap(section)) {
    const found = section.get('providers', true)
    if (isAbsent(found)) {
      section.set('providers', doc.createNode({}))
      edits.push('llm-pi-ai.providers')
    } else if (!YAML.isMap(found)) {
      problems.push('llm-pi-ai.providers 不是映射，百炼模型路由未补')
    }
    providers = YAML.isMap(section.get('providers', true)) ? section.get('providers', true) : undefined
  }
  for (const id of LEGACY_MANAGED_PROVIDER_IDS) {
    if (providers?.has(id)) {
      providers.delete(id)
      edits.push(`llm-pi-ai.providers.${id}`)
    }
  }
  for (const item of MANAGED_CHAT_PROVIDERS) {
    if (providers === undefined) continue
    const wanted = providerSection(item)
    const existing = providers.get(item.id, true)
    if (!YAML.isMap(existing) || JSON.stringify(existing.toJSON()) !== JSON.stringify(wanted)) {
      providers.set(item.id, doc.createNode(wanted))
      edits.push(`llm-pi-ai.providers.${item.id}`)
    }
  }
  for (const [name, value] of Object.entries(MANAGED_SECTIONS)) {
    if (root.has(name)) continue
    root.set(name, doc.createNode(value))
    edits.push(name)
  }
  const selected = root.get('agent-default-model', true)
  if (!YAML.isMap(selected)) {
    root.set('agent-default-model', doc.createNode({ ...DEFAULT_CHAT_MODEL }))
    edits.push('agent-default-model')
  } else {
    if (selected.get('provider') !== DEFAULT_CHAT_MODEL.provider) {
      selected.set('provider', DEFAULT_CHAT_MODEL.provider)
      edits.push('agent-default-model.provider')
    }
    if (selected.get('model') !== DEFAULT_CHAT_MODEL.model) {
      selected.set('model', DEFAULT_CHAT_MODEL.model)
      edits.push('agent-default-model.model')
    }
    if (selected.has('reasoningEffort')) {
      selected.delete('reasoningEffort')
      edits.push('agent-default-model.reasoningEffort')
    }
  }
  if (edits.length === 0) return { text: current, changed: false, fatal: false, problems, edits }
  let text = doc.toString()
  if (crlf) text = text.replace(/\r?\n/g, '\r\n')
  if (bom) text = `\uFEFF${text}`
  return { text, changed: text !== current, fatal: false, problems, edits }
}

/**
 * 把上述迁移幂等地落到 <home>/settings.yaml。只在需要改写时加锁；首次改写保留一份备份。
 */
export async function ensureBailianSettings(home = DSH_HOME) {
  const path = join(home, 'settings.yaml')
  const outside = migrateBailianSettingsText(existsSync(path) ? readFileSync(path, 'utf8') : null)
  for (const problem of outside.problems) console.warn(`Cadh settings: ${path}: ${problem}`)
  if (outside.fatal || !outside.changed) return outside
  const { withFileLock, writeFileAtomic } = await import(
    pathToFileURL(join(VENDOR, 'packages', 'util', 'atomic-write', 'lib', 'index.js')).href
  )
  try {
    return await withFileLock(path, async () => {
      const now = existsSync(path) ? readFileSync(path, 'utf8') : null
      const plan = migrateBailianSettingsText(now)
      if (plan.fatal || !plan.changed) return plan
      const backup = `${path}.bailian-20261125.bak`
      if (now !== null && now.trim() !== '' && !existsSync(backup)) {
        copyFileSync(path, backup, fsConstants.COPYFILE_EXCL)
        chmodSync(backup, 0o600)
      }
      await writeFileAtomic(path, plan.text, { mode: 0o600, dirMode: 0o700 })
      console.log(`Cadh settings: ${path}: ${plan.edits.join(', ')}`)
      return plan
    })
  } catch (error) {
    if (!(error instanceof Error) || !LOCK_TIMEOUT.test(error.message)) throw error
    return {
      ...outside,
      fatal: true,
      problems: [...outside.problems, 'settings.yaml 写锁被占用，百炼模型配置未应用；确认没有对话内核在运行后删除该 .lock 再启动'],
    }
  }
}

function readMigrations(path) {
  if (!existsSync(path)) return []
  try {
    const applied = JSON.parse(readFileSync(path, 'utf8'))?.applied
    return Array.isArray(applied) ? applied.filter((item) => typeof item === 'string') : []
  } catch {
    return []
  }
}

// The harness's lock wait has no error code, only this message.
const LOCK_TIMEOUT = /timed out waiting for the writer lock/

function lockOwner(lockPath) {
  try {
    const pid = Number.parseInt(readFileSync(lockPath, 'utf8'), 10)
    return Number.isInteger(pid) && pid > 0 ? pid : null
  } catch {
    return null
  }
}

/**
 * Upgrade <home>/settings.yaml in place. The plan is made without the lock (the harness commits by
 * rename, so a reader never sees half a file); only a start with something to write takes the
 * harness's writer lock and plans again inside it, so a leftover settings.yaml.lock stops only a
 * start that has to write. Writes go to a temp file and are renamed, the pre-migration document is
 * kept once as settings.yaml.<id>.bak, and the one-time step is recorded in the migrations file.
 * A document the harness could not parse is left untouched.
 * @param {string} [home] - agent home holding settings.yaml.
 * @returns {Promise<ReturnType<typeof migrateSettingsText>>}
 */
export async function ensureSettings(home = DSH_HOME) {
  const path = join(home, 'settings.yaml')
  const lockPath = `${path}.lock`
  const markerPath = join(home, SETTINGS_MIGRATIONS_FILE)
  mkdirSync(home, { recursive: true, mode: 0o700 })
  const plan = () => {
    const applied = readMigrations(markerPath)
    const migrated = applied.includes(SETTINGS_MIGRATION_ID)
    const current = existsSync(path) ? readFileSync(path, 'utf8') : null
    return { applied, migrated, current, result: migrateSettingsText(current, { migrated }) }
  }
  const report = (result) => {
    for (const problem of result.problems) console.warn(`Cadh settings: ${path}: ${problem}`)
    return result
  }

  const outside = plan()
  if (outside.result.fatal || (outside.migrated && !outside.result.changed)) {
    const owner = existsSync(lockPath) ? lockOwner(lockPath) : null
    if (owner !== null && !pidAlive(owner)) {
      console.warn(`Cadh settings: 发现残留的写锁 ${lockPath}（记录的进程 ${String(owner)} 已不在运行）。`
        + '这次启动不用改写 settings.yaml，照常启动；但对话内核之后保存默认模型等设置会等锁超时、保存不上。'
        + '确认没有对话内核在运行后删除该 .lock。')
    }
    return report(outside.result)
  }

  const { withFileLock, writeFileAtomic } = await import(
    pathToFileURL(join(VENDOR, 'packages', 'util', 'atomic-write', 'lib', 'index.js')).href
  )
  try {
    return await withFileLock(path, async () => {
      const { applied, migrated, current, result } = plan()
      report(result)
      if (result.fatal) return result
      if (result.changed) {
        if (current !== null && current.trim() !== '' && !migrated) {
          const backup = `${path}.${SETTINGS_MIGRATION_ID}.bak`
          if (!existsSync(backup)) {
            copyFileSync(path, backup, fsConstants.COPYFILE_EXCL)
            chmodSync(backup, 0o600)
          }
        }
        await writeFileAtomic(path, result.text, { mode: 0o600, dirMode: 0o700 })
        console.log(`Cadh settings: ${path}: ${result.edits.join(', ')}`)
      }
      if (!migrated) {
        const record = { applied: [...applied, SETTINGS_MIGRATION_ID] }
        await writeFileAtomic(markerPath, `${JSON.stringify(record, null, 2)}\n`, { mode: 0o600, dirMode: 0o700 })
      }
      return result
    })
  } catch (error) {
    if (!(error instanceof Error) || !LOCK_TIMEOUT.test(error.message)) throw error
    const owner = lockOwner(lockPath)
    const holder = owner === null ? '' : `（记录的进程 ${String(owner)} ${pidAlive(owner) ? '仍在运行' : '已不在运行'}）`
    return report({
      ...outside.result,
      changed: false,
      fatal: true,
      problems: [
        ...outside.result.problems,
        `settings.yaml 需要改写，但写锁 ${lockPath} 一直被占用${holder}，未改动；确认没有对话内核在运行后删除该 .lock 再启动`,
      ],
    })
  }
}

function substitute(text) {
  return text
    .replaceAll('__CDM_WEB_EMBED__', WEB_EMBED)
    .replaceAll('__CDM_WEB_RUNTIME__', WEB_RUNTIME)
    .replaceAll('__CAD_TOOLS_ENTRY__', CAD_TOOLS)
    .replaceAll('__CAD_PERSONA_ENTRY__', CAD_PERSONA)
    .replaceAll('__RESTRICT_TOOLS_ENTRY__', VISIBLE)
}

/**
 * Rename the model ids a DeepSeek gateway knows by other names, in YAML values that are exactly
 * the id (`model: deepseek-flash`, `- id: deepseek-flash`). The bridge maps session model ids the
 * same way (dsh_model_selection), so both must read one DEEPSEEK_MODEL_MAP.
 * @param {string} text - YAML document text.
 * @param {string} [map] - "deepseek-flash=<gateway id>,..."; empty leaves the text as it is.
 * @returns {string}
 */
export function mapModelIds(text, map = process.env.DEEPSEEK_MODEL_MAP ?? '') {
  let out = text
  for (const pair of map.split(',')) {
    const [name = '', wire = ''] = pair.split('=').map((part) => part.trim())
    if (name === '' || wire === '') continue
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    out = out.replace(new RegExp(`(:[ \\t]*)${escaped}([ \\t]*)$`, 'gm'), (_match, before, after) => `${before}${wire}${after}`)
  }
  return out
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
  writeFile(join(dest, 'cordis.patch.yml'), mapModelIds(substitute(readFileSync(join(PROFILE_SRC, 'cordis.patch.yml'), 'utf8'))))
  for (const presetId of ['drawing', 'drawing-axis']) {
    const presetDest = join(DSH_HOME, '.agent-presets', presetId)
    mkdirSync(presetDest, { recursive: true })
    writeFile(join(presetDest, 'preset.yml'), readFileSync(join(PROFILE_SRC, 'agent-presets', presetId, 'preset.yml'), 'utf8'))
    writeFile(
      join(presetDest, 'agent.cordis.yml'),
      mapModelIds(substitute(readFileSync(join(PROFILE_SRC, 'agent-presets', presetId, 'agent.cordis.yml'), 'utf8'))),
    )
  }
  return dest
}

const ENDPOINT_VARIABLES = ['DEEPSEEK_BASE_URL', 'DEEPSEEK_MODEL_MAP']

/**
 * Copy this machine's model endpoint settings (endpoints.json beside credentials.json: a DeepSeek
 * gateway's DEEPSEEK_BASE_URL and DEEPSEEK_MODEL_MAP) into env where it does not set them already;
 * the bridge reads the same file (cdm_ir.vnext.credentials.load_endpoint_environment).
 * @param {NodeJS.ProcessEnv} [env]
 * @param {string} [path]
 * @returns {string[]} the names set.
 */
export function loadEndpointEnvironment(env = process.env, path = join(process.env.CDM_IR_HOME || join(homedir(), '.cdm-ir'), 'endpoints.json')) {
  let data
  try {
    data = existsSync(path) ? JSON.parse(readFileSync(path, 'utf8')) : null
  } catch {
    return []
  }
  if (data === null || typeof data !== 'object' || Array.isArray(data)) return []
  const applied = []
  for (const name of ENDPOINT_VARIABLES) {
    const value = data[name]
    if (typeof value === 'string' && value.trim() !== '' && !(env[name] ?? '').trim()) {
      env[name] = value.trim()
      applied.push(name)
    }
  }
  return applied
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
  for (const name of ['DEEPSEEK_BASE_URL', 'DEEPSEEK_MODEL_MAP']) {
    hash.update(`${name}=${process.env[name] ?? ''}`).update('\0')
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
  const settings = await ensureSettings()
  if (settings.fatal) throw new Error(`Cadh 对话内核未启动：${settings.problems.join('；')}`)
  const bailian = await ensureBailianSettings()
  if (bailian.fatal) throw new Error(`Cadh 对话内核未启动：${bailian.problems.join('；')}`)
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

function isMainModule() {
  if (!process.argv[1]) return false
  try {
    return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))
  } catch {
    return false
  }
}

if (isMainModule()) {
  loadEndpointEnvironment()
  if (process.argv.includes('--stop')) {
    await stop()
    console.log('Cadh agent stopped')
  } else if (process.argv.includes('--check-registration')) {
    process.exitCode = checkRegistration()
  } else {
    await start()
  }
}
