import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { after, describe, it } from 'node:test'
import { fileURLToPath } from 'node:url'
import {
  ensureSettings,
  loadEndpointEnvironment,
  mapModelIds,
  migrateBailianSettingsText,
  migrateSettingsText,
  SETTINGS_MIGRATION_ID,
  SETTINGS_MIGRATIONS_FILE,
} from './start-host.mjs'

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..', '..')
const PROFILE = join(REPO_ROOT, 'desktop', 'dsh', 'profile', 'cdm-drawing')
const VENDOR = join(REPO_ROOT, 'third_party', 'deepseek-harness')

// The vendor tree is not tracked (see third_party/deepseek-harness.vendor.json): without it the
// harness parsers this suite needs are simply absent, so report that instead of a module error.
if (!existsSync(join(VENDOR, 'package.json'))) {
  console.log('start-host.test.mjs: skipped — third_party/deepseek-harness is not restored; run bash tools/vendor_sync.sh')
  process.exit(0)
}

const jsYaml = createRequire(join(VENDOR, 'package.json'))('js-yaml')
const YAML = createRequire(join(VENDOR, 'packages', 'settings', 'settings-file', 'package.json'))('yaml')
const SCHEMA = jsYaml.DEFAULT_SCHEMA.extend([
  new jsYaml.Type('tag:yaml.org,2002:js', { kind: 'scalar', construct: (source) => ({ js: source }) }),
])

function parseProfile(text) {
  return jsYaml.load(text, { schema: SCHEMA })
}

// Same reader as the harness settings-file: a document with errors is rejected at boot.
function parseSettings(text) {
  const doc = YAML.parseDocument(text, { prettyErrors: true })
  assert.deepEqual(doc.errors.map((error) => error.code), [], `invalid YAML:\n${text}`)
  return doc.toJS() ?? {}
}

// Same steps as settings-file's writer: patch one namespace of the cached document, re-render.
function harnessPersist(text, namespace, section) {
  const doc = YAML.parseDocument(text)
  doc.setIn([namespace], doc.createNode(section))
  return doc.toString()
}

function row(rows, id) {
  return rows.find((entry) => entry.id === id)
}

function leafPaths(value, prefix, out) {
  if (value !== null && typeof value === 'object') {
    const entries = Array.isArray(value) ? value.map((item, index) => [String(index), item]) : Object.entries(value)
    if (entries.length === 0) out.set(prefix, JSON.stringify(value))
    for (const [key, item] of entries) leafPaths(item, prefix === '' ? key : `${prefix}.${key}`, out)
  } else {
    out.set(prefix, JSON.stringify(value))
  }
  return out
}

function changedPaths(before, afterValue) {
  const left = leafPaths(before, '', new Map())
  const right = leafPaths(afterValue, '', new Map())
  return [...new Set([...left.keys(), ...right.keys()])].filter((key) => left.get(key) !== right.get(key)).sort()
}

// Everything outside `allowed` (path prefixes) must come through the migration unchanged.
function assertOnlyChanged(beforeText, afterText, allowed) {
  const unexpected = changedPaths(parseSettings(beforeText), parseSettings(afterText))
    .filter((path) => !allowed.some((prefix) => path === prefix || path.startsWith(`${prefix}.`)))
  assert.deepEqual(unexpected, [], 'migration changed fields outside its remit')
}

function migrate(text, options) {
  const result = migrateSettingsText(text, options)
  assert.equal(result.fatal, false, result.problems.join('; '))
  return result
}

// Byte copy of the live ~/.cdm-ir settings.yaml: old start-host blocks plus the default model
// the harness persisted when the bridge selected the pi-ai route.
const LIVE = `llm-pi-ai:
  providers:
    qwen38-max:
      displayName: Qwen 3.8 Max (DashScope)
      apiKeyEnv: DASHSCOPE_API_KEY
      api: openai-completions
      baseURL: https://dashscope.aliyuncs.com/compatible-mode/v1
      models:
        - id: qwen3.8-max
          name: qwen3.8-max
          contextWindow: 262144
          maxTokens: 8192
    qwen-flash:
      displayName: Qwen Flash (DashScope)
      apiKeyEnv: DASHSCOPE_API_KEY
      api: openai-completions
      baseURL: https://dashscope.aliyuncs.com/compatible-mode/v1
      models:
        - id: qwen-flash
          name: qwen-flash
          contextWindow: 131072
          maxTokens: 8192
    qwen-plus:
      displayName: Qwen Plus (DashScope)
      apiKeyEnv: DASHSCOPE_API_KEY
      api: openai-completions
      baseURL: https://dashscope.aliyuncs.com/compatible-mode/v1
      models:
        - id: qwen-plus
          name: qwen-plus
          contextWindow: 131072
          maxTokens: 8192
    qwen-turbo:
      displayName: Qwen Turbo (DashScope)
      apiKeyEnv: DASHSCOPE_API_KEY
      api: openai-completions
      baseURL: https://dashscope.aliyuncs.com/compatible-mode/v1
      models:
        - id: qwen-turbo
          name: qwen-turbo
          contextWindow: 131072
          maxTokens: 8192
    deepseek-v4-flash:
      displayName: DeepSeek V4.1 Flash
      apiKeyEnv: DEEPSEEK_API_KEY
      api: openai-completions
      baseURL: https://api.deepseek.com
      models:
        - id: deepseek-flash
          name: deepseek-flash
          contextWindow: 1048576
          maxTokens: 32768

ui-theme:
  preference: dark

agent-loop:
  maxParallelToolCalls: 4
agent-default-model:
  provider: deepseek-v4-flash
  model: deepseek-flash
`

const DSF = 'llm-pi-ai.providers.deepseek-v4-flash'
const ONE_TIME_FIELDS = [
  `${DSF}.displayName`,
  `${DSF}.reasoning`,
  `${DSF}.models.0.maxTokens`,
  `${DSF}.models.0.reasoningEfforts`,
  'agent-default-model.provider',
]
const NEW_ROUTE_FIELDS = {
  displayName: 'DeepSeek V4.1 Flash（旧路由）',
  reasoning: 'max',
  maxTokens: 131072,
  reasoningEfforts: { off: null, high: 'high', max: 'max' },
}

function withDefault(text, block) {
  return text.replace(/agent-default-model:\n(?: {2}.*\n?)*/, block)
}

const LIVE_AFTER = migrate(LIVE).text

describe('settings.yaml migration (pure planner)', () => {
  it('A: upgrades the live copy field by field and nothing else', () => {
    const result = migrate(LIVE)
    assert.equal(result.changed, true)
    const settings = parseSettings(result.text)
    const route = settings['llm-pi-ai'].providers['deepseek-v4-flash']
    assert.equal(route.displayName, NEW_ROUTE_FIELDS.displayName)
    assert.equal(route.reasoning, 'max')
    assert.equal(route.models[0].maxTokens, 131072)
    assert.deepEqual(route.models[0].reasoningEfforts, NEW_ROUTE_FIELDS.reasoningEfforts)
    assert.deepEqual(settings['agent-default-model'], { provider: 'deepseek-official', model: 'deepseek-flash' })
    assertOnlyChanged(LIVE, result.text, ONE_TIME_FIELDS)
    assert.deepEqual(result.edits.sort(), [
      `${DSF}.displayName`,
      `${DSF}.models[deepseek-flash].maxTokens`,
      `${DSF}.models[deepseek-flash].reasoningEfforts`,
      `${DSF}.reasoning`,
      'agent-default-model.provider',
    ].sort())
  })

  it('A: running it again (with or without the marker) changes nothing', () => {
    for (const migrated of [false, true]) {
      const again = migrate(LIVE_AFTER, { migrated })
      assert.equal(again.changed, false)
      assert.equal(again.text, LIVE_AFTER)
    }
  })

  it('A2/A3/A4: harness writes after the migration survive the next start untouched', () => {
    const selected = harnessPersist(LIVE_AFTER, 'agent-default-model', {
      provider: 'deepseek-official', model: 'deepseek-flash', reasoningEffort: 'max',
    })
    assert.equal(migrate(selected, { migrated: true }).text, selected)
    assert.equal(migrate(selected, { migrated: false }).text, selected)
    const roundTrip = YAML.parseDocument(LIVE_AFTER).toString()
    assert.equal(migrate(roundTrip, { migrated: true }).text, roundTrip)
  })

  it('B: a managed Qwen route customised through the Cadh UI is never restored', () => {
    const live = parseSettings(LIVE_AFTER)['llm-pi-ai']
    const custom = harnessPersist(LIVE_AFTER, 'llm-pi-ai', {
      ...live,
      providers: {
        ...live.providers,
        'qwen38-max': {
          displayName: 'Qwen 3.8 Max (intl)',
          api: 'openai-completions',
          baseURL: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
          models: [{ id: 'qwen3.8-max', name: 'qwen3.8-max' }],
          apiKeyEnv: 'CDM_QWEN38_MAX_API_KEY',
        },
      },
    })
    for (const migrated of [false, true]) assert.equal(migrate(custom, { migrated }).text, custom)
    const legacyCustom = custom.replace(
      /agent-default-model:\n(?: {2}.*\n?)*/,
      'agent-default-model:\n  provider: deepseek-v4-flash\n  model: deepseek-flash\n',
    ).replace('DeepSeek V4.1 Flash（旧路由）', 'DeepSeek V4.1 Flash')
    const result = migrate(legacyCustom)
    assert.deepEqual(parseSettings(result.text)['llm-pi-ai'].providers['qwen38-max'].apiKeyEnv, 'CDM_QWEN38_MAX_API_KEY')
    assertOnlyChanged(legacyCustom, result.text, ONE_TIME_FIELDS)
  })

  it('C: user keys, comments and a changed baseURL in the managed DeepSeek route are kept', () => {
    const input = LIVE.replace(
      '    deepseek-v4-flash:\n      displayName: DeepSeek V4.1 Flash\n',
      '    deepseek-v4-flash:\n      displayName: DeepSeek V4.1 Flash\n      # proxy for the office network\n      timeoutMs: 600000\n      headers:\n        x-office: "1"\n',
    ).replace('      baseURL: https://api.deepseek.com\n', '      baseURL: https://office-proxy.example/deepseek\n')
    const result = migrate(input)
    const route = parseSettings(result.text)['llm-pi-ai'].providers['deepseek-v4-flash']
    assert.equal(route.timeoutMs, 600000)
    assert.deepEqual(route.headers, { 'x-office': '1' })
    assert.equal(route.baseURL, 'https://office-proxy.example/deepseek')
    assert.ok(result.text.includes('# proxy for the office network'))
    assertOnlyChanged(input, result.text, ONE_TIME_FIELDS)
  })

  it('C: route fields the user already changed from the old managed values are left alone', () => {
    const input = LIVE
      .replace('      displayName: DeepSeek V4.1 Flash\n', '      displayName: My DeepSeek\n      reasoning: high\n')
      .replace('          maxTokens: 32768\n', '          maxTokens: 65536\n          reasoningEfforts:\n            high: high\n')
    const result = migrate(input)
    const route = parseSettings(result.text)['llm-pi-ai'].providers['deepseek-v4-flash']
    assert.equal(route.displayName, 'My DeepSeek')
    assert.equal(route.reasoning, 'high')
    assert.equal(route.models[0].maxTokens, 65536)
    assert.deepEqual(route.models[0].reasoningEfforts, { high: 'high' })
    assertOnlyChanged(input, result.text, ['agent-default-model.provider'])
  })

  it('D/E/F/N: column-0 comments, blank lines, trailing spaces and quoted keys stay valid, no duplicates', () => {
    const cases = {
      D: LIVE.replace('    qwen-plus:\n      displayName: Qwen Plus (DashScope)\n', '    qwen-plus:\n      displayName: Qwen Plus (DashScope)\n# keep plus on the cheap tier\n'),
      E: LIVE.replace('    qwen-turbo:\n      displayName: Qwen Turbo (DashScope)\n', '    qwen-turbo:\n      displayName: Qwen Turbo (DashScope)\n\n'),
      F: LIVE.replace('    qwen-flash:\n', '    qwen-flash: \n'),
      N: LIVE.replace('    qwen-turbo:\n', "    'qwen-turbo':\n"),
    }
    for (const [name, input] of Object.entries(cases)) {
      const result = migrate(input)
      const doc = YAML.parseDocument(result.text)
      assert.deepEqual(doc.errors.map((error) => error.code), [], `${name} wrote invalid YAML`)
      assert.equal(Object.keys(parseSettings(result.text)['llm-pi-ai'].providers).length, 5, `${name} duplicated a route`)
      assertOnlyChanged(input, result.text, ONE_TIME_FIELDS)
      assert.equal(migrate(result.text).text, result.text, `${name} is not idempotent`)
    }
    assert.ok(migrate(cases.D).text.includes('# keep plus on the cheap tier'))
  })

  it('G: CRLF documents are migrated and keep CRLF line endings', () => {
    const input = LIVE.replaceAll('\n', '\r\n')
    const result = migrate(input)
    assert.equal(result.changed, true)
    assert.ok(!/[^\r]\n/.test(result.text), 'a bare LF slipped in')
    assert.equal(parseSettings(result.text)['llm-pi-ai'].providers['deepseek-v4-flash'].models[0].maxTokens, 131072)
    assertOnlyChanged(input, result.text, ONE_TIME_FIELDS)
    assert.equal(migrate(result.text).text, result.text)
  })

  it('G2: a leading BOM is kept', () => {
    const result = migrate(`\uFEFF${LIVE}`)
    assert.equal(result.changed, true)
    assert.equal(result.text, `\uFEFF${LIVE_AFTER}`)
    assert.equal(migrate(result.text).text, result.text)
  })

  it('H/I: empty and missing files get the managed sections and no default model', () => {
    for (const input of ['', '\n', '# only a comment\n', null]) {
      const result = migrate(input)
      const settings = parseSettings(result.text)
      assert.deepEqual(Object.keys(settings['llm-pi-ai'].providers), ['qwen38-max', 'qwen-flash', 'qwen-plus', 'qwen-turbo', 'deepseek-v4-flash'])
      const route = settings['llm-pi-ai'].providers['deepseek-v4-flash']
      assert.equal(route.displayName, NEW_ROUTE_FIELDS.displayName)
      assert.deepEqual(route.models, [{
        id: 'deepseek-flash', name: 'deepseek-flash', contextWindow: 1048576, maxTokens: 131072,
        reasoningEfforts: NEW_ROUTE_FIELDS.reasoningEfforts,
      }])
      assert.deepEqual(settings['ui-theme'], { preference: 'dark' })
      assert.deepEqual(settings['agent-loop'], { maxParallelToolCalls: 4 })
      assert.equal(settings['agent-default-model'], undefined)
      assert.equal(migrate(result.text).text, result.text)
    }
    assert.ok(migrate('# only a comment\n').text.includes('# only a comment'))
  })

  it('J: malformed documents and non-map roots are reported and returned untouched', () => {
    for (const input of [
      'llm-pi-ai:\n  providers:\n    qwen38-max:\n      displayName: "unterminated\n',
      'a: 1\na: 2\n',
      '- just\n- a list\n',
      'plain scalar\n',
    ]) {
      const result = migrateSettingsText(input)
      assert.equal(result.fatal, true)
      assert.equal(result.changed, false)
      assert.equal(result.text, input)
      assert.match(result.problems[0], /未迁移、未改动/)
    }
  })

  it('J2: a cascade of parse errors is reported by its first three and the total', () => {
    const input = LIVE.replace('llm-pi-ai:\n', ' llm-pi-ai:\n')
    const total = YAML.parseDocument(input).errors.length
    assert.ok(total > 3, `expected a cascade, got ${String(total)} errors`)
    const result = migrateSettingsText(input)
    assert.equal(result.fatal, true)
    assert.equal(result.text, input)
    assert.equal(result.problems[0].match(/[A-Z_]+ 第 \d+ 行第 \d+ 列/g)?.length, 3)
    assert.match(result.problems[0], new RegExp(`共 ${String(total)} 处`))
  })

  it('K/L/M2: deliberate default-model choices are never rewritten', () => {
    const choices = [
      'agent-default-model:\n  provider: qwen38-max\n  model: qwen3.8-max\n',
      'agent-default-model:\n  provider: deepseek-official\n  model: deepseek-flash\n  reasoningEffort: high\n',
      'agent-default-model:\n  provider: deepseek-official\n  model: deepseek-flash\n  reasoningEffort: "off"\n',
    ]
    for (const block of choices) {
      const input = withDefault(LIVE_AFTER, block)
      for (const migrated of [false, true]) assert.equal(migrate(input, { migrated }).text, input)
    }
  })

  it('M: after the one-time migration a pi-ai default at a lower effort is left as the user set it', () => {
    const piAiHigh = 'agent-default-model:\n  provider: deepseek-v4-flash\n  model: deepseek-flash\n  reasoningEffort: high\n'
    const chosen = withDefault(LIVE_AFTER, piAiHigh)
    assert.equal(migrate(chosen, { migrated: true }).text, chosen)
    const firstStart = migrate(withDefault(LIVE, piAiHigh))
    assert.deepEqual(parseSettings(firstStart.text)['agent-default-model'], {
      provider: 'deepseek-official', model: 'deepseek-flash', reasoningEffort: 'high',
    })
  })

  it('O: look-alike keys in other sections are not touched', () => {
    const input = `${LIVE}llm-deepseek:\n  modelNotes:\n    deepseek-v4-flash:\n      note: keep\n`
    const result = migrate(input)
    assert.deepEqual(parseSettings(result.text)['llm-deepseek'], { modelNotes: { 'deepseek-v4-flash': { note: 'keep' } } })
    assertOnlyChanged(input, result.text, ONE_TIME_FIELDS)
  })

  it('only adds missing managed routes and sections; user routes and values stay', () => {
    const input = `llm-pi-ai:
  providers:
    my-gateway:
      displayName: My Gateway
      apiKeyEnv: CDM_MY_GATEWAY_API_KEY
      api: openai-completions
      baseURL: https://gateway.example/v1
      models:
        - id: gw-model
          name: gw-model
ui-theme:
  preference: light
`
    const result = migrate(input)
    const settings = parseSettings(result.text)
    assert.deepEqual(Object.keys(settings['llm-pi-ai'].providers), ['my-gateway', 'qwen38-max', 'qwen-flash', 'qwen-plus', 'qwen-turbo', 'deepseek-v4-flash'])
    assert.deepEqual(settings['ui-theme'], { preference: 'light' })
    assertOnlyChanged(input, result.text, [
      'llm-pi-ai.providers.qwen38-max', 'llm-pi-ai.providers.qwen-flash', 'llm-pi-ai.providers.qwen-plus',
      'llm-pi-ai.providers.qwen-turbo', DSF, 'agent-loop',
    ])
  })
})

describe('ensureSettings on disk', () => {
  const roots = []
  const home = () => {
    const dir = mkdtempSync(join(tmpdir(), 'cadh-settings-'))
    roots.push(dir)
    return join(dir, 'home')
  }
  after(() => { for (const dir of roots) rmSync(dir, { recursive: true, force: true }) })

  const marker = (dir) => JSON.parse(readFileSync(join(dir, SETTINGS_MIGRATIONS_FILE), 'utf8'))
  const backupName = `settings.yaml.${SETTINGS_MIGRATION_ID}.bak`

  it('migrates once: backup of the original, atomic 0600 write, marker; second start is a no-op', async () => {
    const dir = home()
    mkdirSync(dir, { recursive: true })
    const path = join(dir, 'settings.yaml')
    writeFileSync(path, LIVE, { mode: 0o644 })
    const first = await ensureSettings(dir)
    assert.equal(first.changed, true)
    assert.equal(readFileSync(path, 'utf8'), LIVE_AFTER)
    assert.equal(statSync(path).mode & 0o777, 0o600)
    assert.equal(readFileSync(join(dir, backupName), 'utf8'), LIVE)
    assert.equal(statSync(join(dir, backupName)).mode & 0o777, 0o600)
    assert.deepEqual(marker(dir), { applied: [SETTINGS_MIGRATION_ID] })
    assert.deepEqual(readdirSync(dir).sort(), [SETTINGS_MIGRATIONS_FILE, 'settings.yaml', backupName].sort())

    const selected = withDefault(readFileSync(path, 'utf8'),
      'agent-default-model:\n  provider: deepseek-v4-flash\n  model: deepseek-flash\n  reasoningEffort: high\n')
    writeFileSync(path, selected)
    const second = await ensureSettings(dir)
    assert.equal(second.changed, false)
    assert.equal(readFileSync(path, 'utf8'), selected)
    assert.equal(readFileSync(join(dir, backupName), 'utf8'), LIVE)
    assert.deepEqual(marker(dir), { applied: [SETTINGS_MIGRATION_ID] })
  })

  it('creates a fresh home with the new values and records the migration', async () => {
    const dir = home()
    const result = await ensureSettings(dir)
    assert.equal(result.changed, true)
    const path = join(dir, 'settings.yaml')
    assert.equal(statSync(path).mode & 0o777, 0o600)
    assert.equal(parseSettings(readFileSync(path, 'utf8'))['llm-pi-ai'].providers['deepseek-v4-flash'].models[0].maxTokens, 131072)
    assert.ok(!existsSync(join(dir, backupName)))
    assert.deepEqual(marker(dir), { applied: [SETTINGS_MIGRATION_ID] })
  })

  it('leaves a malformed file, its mode and the marker untouched', async () => {
    const dir = home()
    mkdirSync(dir, { recursive: true })
    const path = join(dir, 'settings.yaml')
    const broken = 'llm-pi-ai:\n  providers:\n    qwen38-max:\n      displayName: "unterminated\n'
    writeFileSync(path, broken, { mode: 0o640 })
    const result = await ensureSettings(dir)
    assert.equal(result.fatal, true)
    assert.equal(readFileSync(path, 'utf8'), broken)
    assert.equal(statSync(path).mode & 0o777, 0o640)
    assert.deepEqual(readdirSync(dir), ['settings.yaml'])
  })

  it('keeps CRLF on disk and keeps earlier entries in the migrations file', async () => {
    const dir = home()
    mkdirSync(dir, { recursive: true })
    const path = join(dir, 'settings.yaml')
    writeFileSync(path, LIVE.replaceAll('\n', '\r\n'))
    writeFileSync(join(dir, SETTINGS_MIGRATIONS_FILE), '{"applied":["older"]}\n')
    await ensureSettings(dir)
    const text = readFileSync(path, 'utf8')
    assert.ok(text.includes('\r\n') && !/[^\r]\n/.test(text))
    assert.deepEqual(marker(dir), { applied: ['older', SETTINGS_MIGRATION_ID] })
  })

  it('never overwrites a backup that is already there', async () => {
    const dir = home()
    mkdirSync(dir, { recursive: true })
    const path = join(dir, 'settings.yaml')
    writeFileSync(path, LIVE)
    writeFileSync(join(dir, backupName), 'earlier backup\n')
    await ensureSettings(dir)
    assert.equal(readFileSync(path, 'utf8'), LIVE_AFTER)
    assert.equal(readFileSync(join(dir, backupName), 'utf8'), 'earlier backup\n')
  })

  it('two starts at once write once and plan again under the lock', async () => {
    const dir = home()
    mkdirSync(dir, { recursive: true })
    const path = join(dir, 'settings.yaml')
    writeFileSync(path, LIVE)
    const results = await Promise.all([ensureSettings(dir), ensureSettings(dir)])
    assert.deepEqual(results.map((result) => result.changed).sort(), [false, true])
    assert.equal(readFileSync(path, 'utf8'), LIVE_AFTER)
    assert.equal(readFileSync(join(dir, backupName), 'utf8'), LIVE)
    assert.deepEqual(marker(dir), { applied: [SETTINGS_MIGRATION_ID] })
  })

  // A process that has exited: its pid is what a crashed writer leaves in the lock.
  const deadPid = () => spawnSync(process.execPath, ['-e', '']).pid

  async function withWarnings(run) {
    const warnings = []
    const original = console.warn
    console.warn = (...args) => { warnings.push(args.join(' ')) }
    try {
      return { result: await run(), warnings }
    } finally {
      console.warn = original
    }
  }

  it('a leftover writer lock does not stop a start that has nothing to write', async () => {
    const dir = home()
    mkdirSync(dir, { recursive: true })
    const path = join(dir, 'settings.yaml')
    writeFileSync(path, LIVE_AFTER)
    writeFileSync(join(dir, SETTINGS_MIGRATIONS_FILE), `{"applied":["${SETTINGS_MIGRATION_ID}"]}\n`)
    writeFileSync(`${path}.lock`, `${String(deadPid())}\n`)
    const started = Date.now()
    const { result, warnings } = await withWarnings(() => ensureSettings(dir))
    assert.ok(Date.now() - started < 1000, 'waited for a lock it did not need')
    assert.equal(result.fatal, false)
    assert.equal(result.changed, false)
    assert.equal(readFileSync(path, 'utf8'), LIVE_AFTER)
    assert.ok(existsSync(`${path}.lock`), 'removing the lock is left to the operator')
    assert.match(warnings.join('\n'), /残留的写锁 .*settings\.yaml\.lock（记录的进程 \d+ 已不在运行）.*删除该 \.lock/)
  })

  it('a leftover writer lock stops a start that has to migrate, in Chinese, with nothing written', async () => {
    const dir = home()
    mkdirSync(dir, { recursive: true })
    const path = join(dir, 'settings.yaml')
    writeFileSync(path, LIVE)
    writeFileSync(`${path}.lock`, `${String(deadPid())}\n`)
    const { result } = await withWarnings(() => ensureSettings(dir))
    assert.equal(result.fatal, true)
    assert.equal(result.changed, false)
    assert.match(result.problems.at(-1),
      /需要改写，但写锁 .*settings\.yaml\.lock 一直被占用（记录的进程 \d+ 已不在运行），未改动；确认没有对话内核在运行后删除该 \.lock 再启动/)
    assert.doesNotMatch(result.problems.join('\n'), /atomic-write|timed out/)
    assert.equal(readFileSync(path, 'utf8'), LIVE)
    assert.deepEqual(readdirSync(dir).sort(), ['settings.yaml', 'settings.yaml.lock'])
  })
})

describe('cdm-drawing profile model settings', () => {
  const patch = parseProfile(readFileSync(join(PROFILE, 'cordis.patch.yml'), 'utf8'))
  const BAILIAN = { provider: 'bailian-deepseek', model: 'deepseek-v4.1-flash', maxTokens: 131072 }

  it('pins the default model on Bailian and retires the native DeepSeek routes', () => {
    assert.deepEqual(row(patch, 'agent-default-model').config, { provider: 'bailian-deepseek', model: 'deepseek-v4.1-flash' })
    assert.equal(row(patch, 'llm-deepseek').disabled, true)
    assert.equal(row(patch, 'web-search-deepseek').disabled, true)
  })

  for (const preset of ['drawing', 'drawing-axis']) {
    const plan = parseProfile(readFileSync(join(PROFILE, 'agent-presets', preset, 'agent.cordis.yml'), 'utf8'))

    it(`${preset} preset caps compaction summaries on the Bailian route`, () => {
      const compaction = row(row(plan, 'compaction').config, 'compaction-basic')
      assert.deepEqual(compaction.config, {
        modelPolicies: [
          { provider: 'bailian-deepseek', model: 'deepseek-v4.1-flash', maxTokens: 65536 },
        ],
      })
      const pruner = row(row(plan, 'compaction').config, 'tool-result-pruner')
      assert.deepEqual(pruner.config, { thresholdChars: 8192, headChars: 4096, tailChars: 1024 })
    })

    it(`${preset} preset pins sub-agents to the Bailian V4.1 Flash route`, () => {
      const delegation = row(plan, 'delegation').config
      for (const id of ['tool-subagent', 'tool-subagent-fork']) {
        assert.deepEqual(row(delegation, id).config.agentOptions, BAILIAN, id)
      }
    })
  }
})

describe('Bailian settings migration', () => {
  it('collapses the old managed routes to exactly two Bailian models', () => {
    const result = migrateBailianSettingsText(LIVE)
    assert.equal(result.fatal, false)
    assert.equal(result.changed, true)
    const settings = parseSettings(result.text)
    assert.deepEqual(Object.keys(settings['llm-pi-ai'].providers).sort(), ['bailian-deepseek', 'bailian-qwen'])
    assert.deepEqual(settings['agent-default-model'], { provider: 'bailian-deepseek', model: 'deepseek-v4.1-flash' })
    assert.equal(migrateBailianSettingsText(result.text).changed, false)
  })
})

describe('a DeepSeek gateway', () => {
  it('renames exactly the mapped model ids in YAML values', () => {
    const text = [
      '# 模型 id deepseek-flash 即 V4.1 Flash',
      'models:',
      '  - id: deepseek-flash',
      '  - id: deepseek-flash-preview',
      'agent-default-model:',
      '  provider: deepseek-official',
      '  model: deepseek-flash',
      '',
    ].join('\n')

    const mapped = mapModelIds(text, ' deepseek-flash = gateway-flash-1017 ,broken')

    assert.equal(mapped, text.replace('id: deepseek-flash\n', 'id: gateway-flash-1017\n').replace('model: deepseek-flash', 'model: gateway-flash-1017'))
    assert.equal(mapModelIds(text, ''), text)
  })

  it('takes the machine endpoints file without overriding variables already set', () => {
    const dir = mkdtempSync(join(tmpdir(), 'cadh-endpoints-'))
    try {
      const path = join(dir, 'endpoints.json')
      writeFileSync(path, JSON.stringify({ DEEPSEEK_BASE_URL: 'https://gateway.example.test/v1', DEEPSEEK_MODEL_MAP: 'deepseek-flash=g', OTHER: 'x' }))
      const env = { DEEPSEEK_MODEL_MAP: 'deepseek-flash=set-here' }

      assert.deepEqual(loadEndpointEnvironment(env, path), ['DEEPSEEK_BASE_URL'])
      assert.deepEqual(env, { DEEPSEEK_MODEL_MAP: 'deepseek-flash=set-here', DEEPSEEK_BASE_URL: 'https://gateway.example.test/v1' })
      writeFileSync(path, '{broken')
      assert.deepEqual(loadEndpointEnvironment({}, path), [])
      assert.deepEqual(loadEndpointEnvironment({}, join(dir, 'missing.json')), [])
    } finally {
      rmSync(dir, { recursive: true, force: true })
    }
  })
})
