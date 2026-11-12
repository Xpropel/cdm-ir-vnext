import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { describe, it } from 'node:test'
import { fileURLToPath } from 'node:url'
import {
  AXIS_ANALYSIS_CAPABILITY_IDS,
  CONSTITUTION_CAPABILITY_IDS,
  DEFAULT_CAD_MAX_PARALLEL_TOOL_CALLS,
  DRAWING_NATIVE_TOOL_IDS,
  EXECUTION_EXCLUSIVE,
  EXECUTION_PARALLEL,
  NEVER_REGISTER_IDS,
  classifyExecutionMode,
  concurrencySafeClassifier,
  createIdRewriter,
  describeTool,
  httpHasB2Schema,
  isNeverRegister,
  isStrictTrue,
  loadConstitutionIds,
  mergeCapabilityRows,
  normalizeCapabilityRow,
  planWireNames,
  projectJsonSchema,
  restrictAllowList,
  sanitizeToolName,
  selectLlmTools,
  shouldForceConstitution,
  strippedKeywordList,
} from './catalog.ts'

const REVIEW_FINDINGS_IDS = [
  'review.findings.record',
  'review.findings.list',
  'ui.reveal_findings',
  'ui.catalog.documents',
  'plan.locate',
]

const HIDDEN_EXTRACTORS = [
  'extract.axis_grid',
  'extract.region_extractor',
  'extract.structure_specialist_ground',
  'extract.title_block_extractor',
]

const HERE = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = join(HERE, '..', '..', '..', '..', '..')
const DUMP = join(REPO_ROOT, 'desktop', 'dsh', 'fixtures', 'capabilities.dump.json')

const DSH_KEYS = new Set([
  'type', 'oneOf', 'properties', 'required', 'additionalProperties',
  'items', 'enum', 'const', 'description', 'title', 'default', 'examples',
])

function assertDshSubset(schema: unknown, label: string): void {
  if (schema === null || typeof schema !== 'object' || Array.isArray(schema)) return
  const node = schema as Record<string, unknown>
  for (const key of Object.keys(node)) {
    assert.ok(DSH_KEYS.has(key), `${label} leaked keyword ${key}`)
  }
  if (node.properties && typeof node.properties === 'object' && !Array.isArray(node.properties)) {
    for (const [name, child] of Object.entries(node.properties as Record<string, unknown>)) {
      assertDshSubset(child, `${label}.${name}`)
    }
  }
  if (node.items) assertDshSubset(node.items, `${label}.items`)
  if (Array.isArray(node.oneOf)) {
    node.oneOf.forEach((child, index) => assertDshSubset(child, `${label}.oneOf[${index}]`))
  }
}

describe('never-register denylist', () => {
  it('rejects commit / admin / internal / bash / fs / web names', () => {
    const samples = [
      ...NEVER_REGISTER_IDS,
      'governance.commit',
      'ledger.commit',
      'something.commit.now',
      'bash',
      'pwsh',
      'run_code',
      'web_search',
      'web_fetch',
      'web.browse',
      'fs.read',
      'extract.parser_pack_ground',
      'compute.ground_index',
      'deterministic.compute.geometry',
      'deterministic.compute.rectilinear_cells',
      'deterministic.compute.atomic_faces',
      'shell.run',
      'python.eval',
    ]
    for (const name of samples) {
      assert.equal(isNeverRegister(name), true, name)
    }
  })

  it('does not reject constitution ids', () => {
    for (const id of CONSTITUTION_CAPABILITY_IDS) {
      assert.equal(isNeverRegister(id), false, id)
    }
  })

  it('drops never-register rows even when a dump marks them enabled+llm', () => {
    const poison = [
      'governance.commit',
      'bash',
      'web_search',
      'extract.parser_pack_ground',
      'compute.ground_index',
      'deterministic.compute.geometry',
    ].map((id) => ({
      capability_id: id,
      purpose: 'poison',
      enabled: true,
      disposition: 'llm',
      input_schema: { type: 'object' },
      output_schema: { type: 'object' },
      l2_hint: '',
      timeout_seconds: 10,
      read_only: true,
      concurrency_safe: true,
    }))
    const picked = selectLlmTools(poison, { forceConstitution: true })
    assert.deepEqual(picked.selected.map((row) => row.capability_id), [])
    assert.equal(picked.skipped.every((row) => row.reason === 'never_register'), true)
  })
})

describe('selectLlmTools', () => {
  it('registers llm constitution ids including enabled=false stubs', () => {
    const rows = [
      {
        capability_id: 'ui.catalog.sheets',
        purpose: 'list',
        enabled: true,
        disposition: 'llm',
        input_schema: { type: 'object' },
        output_schema: { type: 'object' },
        l2_hint: '',
        timeout_seconds: 10,
        read_only: true,
        concurrency_safe: true,
      },
      {
        capability_id: 'extract.structure_schedule_row_extractor',
        purpose: 'stub',
        enabled: false,
        disposition: 'llm',
        input_schema: { type: 'object' },
        output_schema: { type: 'object' },
        l2_hint: '',
        timeout_seconds: 10,
        read_only: true,
        concurrency_safe: true,
      },
    ]
    const live = selectLlmTools(rows, { forceConstitution: false })
    assert.deepEqual(live.selected.map((row) => row.capability_id), [
      'extract.structure_schedule_row_extractor',
      'ui.catalog.sheets',
    ])
    assert.equal(live.selected.find((row) => row.capability_id === 'extract.structure_schedule_row_extractor')?.enabled, false)

    const forced = selectLlmTools(rows, { forceConstitution: true })
    assert.deepEqual(forced.selected.map((row) => row.capability_id), [
      'extract.structure_schedule_row_extractor',
      'ui.catalog.sheets',
    ])
  })

  it('matches constitution.grounded.json', () => {
    const fromFile = loadConstitutionIds(REPO_ROOT)
    assert.deepEqual([...fromFile].sort(), [...CONSTITUTION_CAPABILITY_IDS].sort())
    assert.equal(fromFile.length, CONSTITUTION_CAPABILITY_IDS.length)
    assert.ok(fromFile.includes('plan.list'))
    assert.ok(fromFile.includes('plan.cross_check'))
    assert.ok(fromFile.includes('ui.show_scene'))
    assert.ok(fromFile.includes('ui.show_plan_check'))
    assert.ok(!fromFile.includes('plan.intake'))
  })

  it('carries the review-findings capabilities in the fallback list', () => {
    for (const id of REVIEW_FINDINGS_IDS) {
      assert.ok(CONSTITUTION_CAPABILITY_IDS.includes(id), id)
      assert.equal(isNeverRegister(id), false, id)
    }
    assert.equal(new Set(CONSTITUTION_CAPABILITY_IDS).size, CONSTITUTION_CAPABILITY_IDS.length)
  })
})

describe('wire names', () => {
  it('sanitises ids to the provider charset', () => {
    assert.equal(sanitizeToolName('ui.show_sheet'), 'ui_show_sheet')
    assert.equal(sanitizeToolName('review.findings.record'), 'review_findings_record')
    assert.equal(sanitizeToolName('a-b/c d'), 'a-b_c_d')
    assert.equal(sanitizeToolName('bash'), 'bash')
  })

  it('gives every constitution id a distinct provider-safe name', () => {
    const plan = planWireNames(CONSTITUTION_CAPABILITY_IDS)
    assert.deepEqual(plan.collisions, [])
    assert.equal(Object.keys(plan.wireNames).length, CONSTITUTION_CAPABILITY_IDS.length)
    for (const [name, id] of Object.entries(plan.wireNames)) {
      assert.match(name, /^[A-Za-z0-9_-]{1,64}$/, id)
      assert.equal(name, sanitizeToolName(id))
    }
    for (const id of REVIEW_FINDINGS_IDS) {
      assert.equal(plan.wireNames[sanitizeToolName(id)], id)
    }
  })

  it('keeps the first id when sanitised names collide', () => {
    const plan = planWireNames(['a.b_c', 'a_b.c', 'a.b.c', 'd.e'])
    assert.deepEqual(plan.wireNames, { a_b_c: 'a.b_c', d_e: 'd.e' })
    assert.deepEqual(plan.collisions, [{ name: 'a_b_c', kept: 'a.b_c', dropped: ['a_b.c', 'a.b.c'] }])
  })

  it('rewrites registered dotted ids only at id boundaries', () => {
    const rewrite = createIdRewriter(
      planWireNames(['plan.read', 'ui.show_sheet', 'review.findings.record', 'bash']).wireNames,
    )
    assert.equal(rewrite('先 plan.read，再调 ui.show_sheet.'), '先 plan_read，再调 ui_show_sheet.')
    assert.equal(
      rewrite('{"capability_id": "review.findings.record", "next_hints": [{"tool": "ui.show_sheet"}]}'),
      '{"capability_id": "review_findings_record", "next_hints": [{"tool": "ui_show_sheet"}]}',
    )
    for (const untouched of [
      'ground.plan.read:abc',
      'artifacts/plan.read.md',
      'xplan.read',
      'plan.reader',
      'plan.read_more',
      'plan.read-only',
      'plan.intake',
      'bash',
    ]) {
      assert.equal(rewrite(untouched), untouched, untouched)
    }
    assert.equal(createIdRewriter({ bash: 'bash' })('plan.read'), 'plan.read')
  })
})

describe('schema projector', () => {
  it('strips the rc.5 unsupported keyword list', () => {
    const projected = projectJsonSchema({
      $schema: 'https://json-schema.org/draft/2020-12/schema',
      $id: 'x',
      type: 'object',
      additionalProperties: false,
      properties: {
        drawing_id: { type: 'string', minLength: 1, pattern: '^[A-Z]' },
        fact_refs: {
          type: 'array',
          uniqueItems: true,
          minItems: 1,
          items: { type: 'string', minLength: 1 },
        },
        bbox: {
          type: 'array',
          prefixItems: [{ type: 'number' }, { type: 'number' }],
          items: false,
        },
        page: { type: 'integer', minimum: 1, maximum: 40 },
        flag: { type: ['string', 'null'] },
      },
    })
    assertDshSubset(projected, 'stripped')
    const props = projected.properties as Record<string, Record<string, unknown>>
    assert.deepEqual(props.drawing_id, { type: 'string' })
    assert.deepEqual(props.fact_refs, { type: 'array', items: { type: 'string' } })
    assert.deepEqual(props.bbox, { type: 'array' })
    assert.deepEqual(props.page, { type: 'integer' })
    assert.deepEqual(props.flag, { oneOf: [{ type: 'string' }, { type: 'null' }] })
    assert.ok(strippedKeywordList().includes('$schema'))
    assert.ok(strippedKeywordList().includes('minLength'))
    assert.ok(strippedKeywordList().includes('uniqueItems'))
    assert.ok(strippedKeywordList().includes('prefixItems'))
  })

  it('resolves local $ref and infers enum type', () => {
    const projected = projectJsonSchema({
      $schema: 'https://json-schema.org/draft/2020-12/schema',
      type: 'object',
      additionalProperties: false,
      required: ['view_mode', 'refs'],
      properties: {
        view_mode: { enum: ['2d', '3d'] },
        refs: { $ref: '#/$defs/refs' },
      },
      $defs: {
        refs: { type: 'array', uniqueItems: true, items: { type: 'string', minLength: 1 } },
      },
    })
    assertDshSubset(projected, 'ref')
    const props = projected.properties as Record<string, Record<string, unknown>>
    assert.deepEqual(props.view_mode, { type: 'string', enum: ['2d', '3d'] })
    assert.deepEqual(props.refs, { type: 'array', items: { type: 'string' } })
  })
})

describe('presets and merge', () => {
  it('drawing and drawing-axis share the unrestricted CAD + factory-native set', () => {
    const registered = [
      'ui.catalog.sheets',
      'ui.show_sheet',
      'ui.catalog.regions',
      'extract.sheet_census',
      'ground.query',
      'bash',
    ]
    const drawing = restrictAllowList(registered, 'drawing')
    const axis = restrictAllowList(registered, 'drawing-axis', AXIS_ANALYSIS_CAPABILITY_IDS)
    assert.deepEqual(drawing, axis)
    for (const name of ['ui_catalog_sheets', 'extract_sheet_census', 'ground_query']) {
      assert.ok(drawing.includes(name), name)
    }
    assert.equal(drawing.some((name) => name.includes('.')), false)
    assert.ok(DRAWING_NATIVE_TOOL_IDS.every((id) => drawing.includes(id)))
    assert.ok(DRAWING_NATIVE_TOOL_IDS.includes('read_image'))
    assert.ok(DRAWING_NATIVE_TOOL_IDS.includes('bash'))
    assert.ok(DRAWING_NATIVE_TOOL_IDS.includes('run_code'))
    assert.ok(DRAWING_NATIVE_TOOL_IDS.includes('web_search'))
    assert.ok(DRAWING_NATIVE_TOOL_IDS.includes('str_replace_editor'))
    const drawingIntended = restrictAllowList(CONSTITUTION_CAPABILITY_IDS, 'drawing')
    const axisIntended = restrictAllowList(
      CONSTITUTION_CAPABILITY_IDS,
      'drawing-axis',
      AXIS_ANALYSIS_CAPABILITY_IDS,
    )
    assert.deepEqual(drawingIntended, axisIntended)
    assert.equal(drawingIntended.length, CONSTITUTION_CAPABILITY_IDS.length + DRAWING_NATIVE_TOOL_IDS.length)
    assert.ok(drawingIntended.includes('review_findings_record'))
    assert.ok(drawingIntended.includes('read_image'))
    assert.ok(drawingIntended.includes('bash'))
    assert.deepEqual(drawingIntended, [...drawingIntended].sort((left, right) => left.localeCompare(right)))
  })

  it('merges HTTP rows with dump schemas and detects B2 readiness', () => {
    const http = [{ id: 'ui.show_sheet', purpose: 'show', enabled: true, read_only: false }]
    const dump = [{
      capability_id: 'ui.show_sheet',
      purpose: 'show',
      enabled: false,
      disposition: 'llm',
      input_schema: { type: 'object', properties: { drawing_id: { type: 'string' } } },
      output_schema: { type: 'object' },
      l2_hint: 'hint',
      timeout_seconds: 5,
      concurrency_safe: false,
    }]
    const merged = mergeCapabilityRows(http, dump)
    assert.equal(merged[0].capability_id, 'ui.show_sheet')
    assert.equal(merged[0].enabled, true)
    assert.equal(merged[0].disposition, 'llm')
    assert.deepEqual(merged[0].input_schema, dump[0].input_schema)
    assert.equal(httpHasB2Schema(http), false)
    assert.equal(httpHasB2Schema(dump), true)
    assert.equal(shouldForceConstitution(false, {}), true)
    assert.equal(shouldForceConstitution(true, {}), false)
    assert.equal(shouldForceConstitution(true, { CDM_CAD_TOOLS_FORCE_CONSTITUTION: '1' }), true)
  })

  it('treats B2 HTTP rows as ready without the dump fixture', () => {
    const http = [{
      capability_id: 'ui.show_sheet',
      purpose: 'show a sheet',
      enabled: true,
      disposition: 'llm',
      input_schema: { type: 'object', properties: { drawing_id: { type: 'string' } } },
      output_schema: { type: 'object' },
      l2_hint: 'use ui.show_sheet after catalog',
      timeout_seconds: 30,
      read_only: false,
      concurrency_safe: false,
    }]
    assert.equal(httpHasB2Schema(http), true)
    const rows = mergeCapabilityRows(http, [])
    assert.equal(rows[0].purpose, 'show a sheet')
    assert.equal(rows[0].l2_hint, 'use ui.show_sheet after catalog')
    assert.deepEqual(rows[0].input_schema, http[0].input_schema)
  })

  it('describeTool concatenates purpose and l2 hint', () => {
    assert.equal(describeTool('list sheets', ''), 'list sheets')
    assert.equal(describeTool('list sheets', 'use sheets[]'), 'list sheets\n\nuse sheets[]')
  })
})

describe('dump fixture vs constitution intersection', () => {
  it('selects the dump ∩ constitution set including stubs and projects every input schema', () => {
    const parsed = JSON.parse(readFileSync(DUMP, 'utf8')) as { result: Record<string, unknown>[] }
    const rows = parsed.result.map((raw) => normalizeCapabilityRow(raw)).filter((row) => row !== null)
    const dumpIds = new Set(rows.map((row) => row.capability_id))
    assert.ok(dumpIds.has('ui.show_scene'))
    const intersection = CONSTITUTION_CAPABILITY_IDS.filter(
      (id) => dumpIds.has(id) && !isNeverRegister(id),
    )
    const picked = selectLlmTools(rows, { forceConstitution: false })
    assert.equal(picked.selected.length, intersection.length)
    assert.ok(picked.selected.some((row) => row.enabled === false))
    assert.deepEqual(
      picked.selected.map((row) => row.capability_id),
      [...intersection].sort(),
    )
    assert.equal(picked.skipped.some((row) => row.reason === 'never_register'), true)
    for (const row of picked.selected) {
      const schema = projectJsonSchema(row.input_schema)
      assertDshSubset(schema, row.capability_id)
      assert.ok(schema.type === 'object' || schema.oneOf !== undefined, row.capability_id)
    }
  })

  it('has a row for every constitution id', () => {
    const parsed = JSON.parse(readFileSync(DUMP, 'utf8')) as { result: Record<string, unknown>[] }
    const dumpIds = new Set(parsed.result.map((raw) => normalizeCapabilityRow(raw)?.capability_id))
    const missing = CONSTITUTION_CAPABILITY_IDS.filter((id) => !dumpIds.has(id))
    assert.deepEqual(missing, [], 'stale dump: run desktop/dsh/scripts/export-capabilities-dump.py')
  })
})

describe('execution-mode fail-closed classifier', () => {
  it('treats only boolean true as true', () => {
    assert.equal(isStrictTrue(true), true)
    assert.equal(isStrictTrue(false), false)
    assert.equal(isStrictTrue(undefined), false)
    assert.equal(isStrictTrue(null), false)
    assert.equal(isStrictTrue('true'), false)
    assert.equal(isStrictTrue('false'), false)
    assert.equal(isStrictTrue(1), false)
    assert.equal(DEFAULT_CAD_MAX_PARALLEL_TOOL_CALLS, 4)
  })

  it('fails closed when metadata is missing', () => {
    assert.equal(classifyExecutionMode({}), EXECUTION_EXCLUSIVE)
    assert.equal(classifyExecutionMode({ read_only: true }), EXECUTION_EXCLUSIVE)
    assert.equal(classifyExecutionMode({ idempotent: true }), EXECUTION_EXCLUSIVE)
    assert.equal(concurrencySafeClassifier({
      capability_id: 'ui.catalog.sheets',
      purpose: '',
      enabled: true,
      disposition: 'llm',
      input_schema: {},
      output_schema: {},
      l2_hint: '',
      timeout_seconds: 10,
      read_only: true,
      idempotent: false,
      concurrency: '',
      risk_class: 'low',
      concurrency_safe: false,
    }), undefined)
  })

  it('marks read-only + idempotent as parallel', () => {
    assert.equal(
      classifyExecutionMode({ read_only: true, idempotent: true }),
      EXECUTION_PARALLEL,
    )
    const hook = concurrencySafeClassifier({
      capability_id: 'ui.state.get',
      purpose: '',
      enabled: true,
      disposition: 'llm',
      input_schema: {},
      output_schema: {},
      l2_hint: '',
      timeout_seconds: 5,
      read_only: true,
      idempotent: true,
      concurrency: 'parallel',
      risk_class: 'low',
      concurrency_safe: true,
    })
    assert.equal(typeof hook, 'function')
    assert.equal(hook?.(), true)
  })

  it('keeps writers exclusive even when catalog concurrency_safe is true', () => {
    assert.equal(
      classifyExecutionMode({
        read_only: false,
        idempotent: true,
        concurrency: 'parallel',
      }),
      EXECUTION_EXCLUSIVE,
    )
    const row = normalizeCapabilityRow({
      capability_id: 'extract.axis_grid',
      purpose: 'write',
      enabled: true,
      disposition: 'llm',
      read_only: false,
      idempotent: true,
      concurrency_safe: true,
    })
    assert.equal(row?.concurrency_safe, false)
    assert.equal(classifyExecutionMode(row ?? {}), EXECUTION_EXCLUSIVE)
  })

  it('fails closed on illegal concurrency values', () => {
    assert.equal(
      classifyExecutionMode({ read_only: true, idempotent: true, concurrency: 'maybe' }),
      EXECUTION_EXCLUSIVE,
    )
    assert.equal(
      classifyExecutionMode({ read_only: true, idempotent: true, concurrency: 1 }),
      EXECUTION_EXCLUSIVE,
    )
    assert.equal(
      classifyExecutionMode({ read_only: true, idempotent: true, concurrency: 'exclusive' }),
      EXECUTION_EXCLUSIVE,
    )
    assert.equal(
      classifyExecutionMode({ read_only: 'true', idempotent: true }),
      EXECUTION_EXCLUSIVE,
    )
  })

  it('pins the host agent-loop cap in the drawing profile', () => {
    const patch = readFileSync(
      join(REPO_ROOT, 'desktop', 'dsh', 'profile', 'cdm-drawing', 'cordis.patch.yml'),
      'utf8',
    )
    assert.match(patch, /id: agent-loop/)
    assert.match(patch, /maxParallelToolCalls: 4/)
  })

  it('classifies the dump ∩ constitution set by first-wave rule', () => {
    const parsed = JSON.parse(readFileSync(DUMP, 'utf8')) as { result: Record<string, unknown>[] }
    const rows = parsed.result.map((raw) => normalizeCapabilityRow(raw)).filter((row) => row !== null)
    const picked = selectLlmTools(rows, { forceConstitution: false })
    const parallel = picked.selected.filter((row) => classifyExecutionMode(row) === EXECUTION_PARALLEL)
    const exclusive = picked.selected.filter((row) => classifyExecutionMode(row) === EXECUTION_EXCLUSIVE)
    assert.ok(parallel.some((row) => row.capability_id === 'ui.catalog.sheets'))
    assert.ok(parallel.some((row) => row.capability_id === 'ui.state.get'))
    assert.ok(parallel.some((row) => row.capability_id === 'ground.search_text'))
    assert.equal(
      classifyExecutionMode({ read_only: true, idempotent: true, concurrency: 'parallel' }),
      EXECUTION_PARALLEL,
    )
    assert.ok(exclusive.some((row) => row.capability_id === 'extract.sheet_census'))
    for (const id of HIDDEN_EXTRACTORS) {
      assert.ok(picked.skipped.some((row) => row.id === id), id)
    }
    assert.ok(exclusive.some((row) => row.capability_id === 'ui.show_sheet'))
    assert.ok(exclusive.some((row) => row.capability_id === 'workspace.compose'))
    for (const row of parallel) {
      assert.equal(row.read_only, true, row.capability_id)
      assert.equal(row.idempotent, true, row.capability_id)
    }
    for (const row of exclusive) {
      assert.ok(!(row.read_only && row.idempotent && (row.concurrency === '' || row.concurrency === 'parallel')), row.capability_id)
    }
  })
})
