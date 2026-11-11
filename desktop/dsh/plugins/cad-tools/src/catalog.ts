/**
 * Constitution id list, never-register denylist, dsh-subset schema projector,
 * the llm selector (including enabled=false stubs), and the dotted-id ↔ wire
 * name map. No dsh runtime imports.
 */

import { readFileSync } from 'node:fs'
import { join } from 'node:path'

/** Contract §3.1 LLM-visible ids (constitution.grounded allowed_capabilities). */
export const CONSTITUTION_CAPABILITY_IDS: readonly string[] = [
  'ground.query',
  'ground.expand',
  'ground.search_text',
  'extract.axis_grid',
  'extract.sheet_census',
  'extract.axis_extractor',
  'extract.column_extractor',
  'extract.title_block_extractor',
  'extract.table_extractor',
  'extract.region_extractor',
  'extract.annotation_extractor',
  'extract.dimension_extractor',
  'extract.line_bucket_extractor',
  'extract.block_census_extractor',
  'extract.index_bubble',
  'extract.index_crossref',
  'extract.legend',
  'extract.storey_height',
  'extract.level_elevation',
  'extract.vertical_system',
  'extract.slab_extractor',
  'extract.beam_extractor',
  'extract.structure_wall_band_extractor',
  'extract.structure_schedule_row_extractor',
  'extract.wall_leaf_extractor',
  'extract.door_extractor',
  'extract.window_extractor',
  'extract.opening_symbol_extractor',
  'extract.area_note_extractor',
  'extract.door_window_schedule_extractor',
  'extract.opening_sill_height',
  'extract.annotation_object_end',
  'extract.pingfa_beam_mark',
  'extract.storey_elevation_system',
  'extract.column_schedule_table',
  'extract.section_index_reconcile',
  'extract.structure_specialist_ground',
  'extract.project_skeleton',
  'compute.measure_distance',
  'workspace.compose',
  'governance.validate',
  'view.object.browse',
  'view.object.card',
  'view.object.properties',
  'view.object.relations',
  'view.object.documents',
  'view.evidence.trace',
  'view.governance.summary',
  'view.draft.preview',
  'view.answer.citations',
  'view.2d.descriptor',
  'view.3d.readiness',
  'view.render.request',
  'view.render.scene',
  'view.export.request',
  'ui.state.get',
  'ui.selection.resolve',
  'ui.catalog.sheets',
  'ui.catalog.regions',
  'ui.show_sheet',
  'ui.show_plan_check',
  'ui.show_scene',
  'ui.rotate_view',
  'ui.reset_view',
  'ui.set_display_mode',
  'view.sheet.render',
  'plan.list',
  'plan.read',
  'plan.sections',
  'plan.search',
  'plan.cross_check',
  'plan.consistency_scan',
  'review.plan_overview_check',
  'review.full_plan_against_drawings',
  'review.drawing_evidence_for_plan',
  'review.member_against_plan',
  'review.requirements_against_plan',
  'review.findings.pending',
  'plan.annotate_review',
  'review.findings.record',
  'review.findings.list',
  'ui.reveal_findings',
  'ui.catalog.documents',
  'plan.locate',
  'assist.resolve',
  'plan.read_images',
]

/** task.axis_analysis allowed_capabilities — skill grant, not a tool mask. */
export const AXIS_ANALYSIS_CAPABILITY_IDS: readonly string[] = [
  'ground.search_text',
  'ground.query',
  'ground.expand',
  'extract.axis_grid',
  'compute.measure_distance',
  'workspace.compose',
  'governance.validate',
  'ui.state.get',
  'ui.catalog.sheets',
  'ui.show_sheet',
]

/** dsh factory-native names remounted on the drawing agent plane.
 * Intended-visible merge only — no restrict() mask. pwsh is Darwin-absent. */
export const DRAWING_NATIVE_TOOL_IDS: readonly string[] = [
  'ask_user_question',
  'bash',
  'create_goal',
  'edit',
  'exit_plan_mode',
  'get_goal',
  'glob',
  'grep',
  'interrupt_agent',
  'job_kill',
  'job_list',
  'job_output',
  'list_agents',
  'ralph',
  'read',
  'read_image',
  'run_code',
  'send_message',
  'skill',
  'str_replace_editor',
  'subagent',
  'subagent_fork',
  'todo_write',
  'update_goal',
  'web_fetch',
  'web_search',
  'workflow',
  'write',
]

/** Exact names that must never become CAD capability tools (contract §3.1). */
export const NEVER_REGISTER_IDS: readonly string[] = [
  'governance.commit',
  'ledger.commit',
  'extract.parser_pack_ground',
  'compute.ground_index',
  'deterministic.compute.geometry',
  'deterministic.compute.rectilinear_cells',
  'deterministic.compute.atomic_faces',
  'plan.intake',
  'bash',
  'pwsh',
  'run_code',
  'read',
  'write',
  'edit',
  'glob',
  'grep',
  'str_replace_editor',
  'web',
  'web_search',
  'web_fetch',
  'fs',
]

const NEVER_EXACT = new Set(NEVER_REGISTER_IDS.map((id) => id.toLowerCase()))
const NEVER_PREFIXES = ['web_', 'web.', 'fs_', 'fs.']
const NEVER_SEGMENTS = new Set(['commit', 'shell', 'python'])

const KEEP = new Set([
  'type', 'oneOf', 'properties', 'required', 'additionalProperties',
  'items', 'enum', 'const', 'description', 'title', 'default', 'examples',
])

const STRIP_KEYWORDS = [
  '$schema', '$id', '$ref', '$defs', 'definitions',
  'minLength', 'maxLength', 'minItems', 'maxItems',
  'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'multipleOf',
  'uniqueItems', 'prefixItems', 'contains', 'unevaluatedProperties', 'unevaluatedItems',
  'pattern', 'format', 'patternProperties',
  'anyOf', 'allOf', 'not', 'if', 'then', 'else',
  'dependentRequired', 'dependentSchemas',
] as const

/** Unconstrained object: dsh output subset rejects $schema / minLength / type unions. */
export const ANY_OBJECT = { type: 'object' } as const

/** Model-layer envelope projection (blueprint §2.1). dsh subset: no $schema / minLength. */
export const ENVELOPE_SCHEMA = {
  type: 'object',
  properties: {
    ok: { type: 'boolean' },
    status: { type: 'string', enum: ['ok', 'empty', 'truncated', 'error'] },
    capability_id: { type: 'string' },
    summary: { type: 'string' },
    data: { oneOf: [{ type: 'object' }, { type: 'null' }] },
    counts: {
      type: 'object',
      properties: {
        total: { type: 'integer' },
        returned: { type: 'integer' },
        truncated: { type: 'boolean' },
      },
    },
    refs: {
      type: 'object',
      properties: {
        facts: { type: 'array', items: { type: 'string' } },
        derivations: { type: 'array', items: { type: 'string' } },
        artifacts: { type: 'array', items: { type: 'string' } },
        objects: { type: 'array', items: { type: 'string' } },
        drafts: { type: 'array', items: { type: 'string' } },
      },
    },
    page: { oneOf: [{ type: 'object' }, { type: 'null' }] },
    warnings: { type: 'array', items: { type: 'string' } },
    next_hints: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          tool: { type: 'string' },
          why: { type: 'string' },
        },
      },
    },
    error: { oneOf: [{ type: 'object' }, { type: 'null' }] },
    provenance: { oneOf: [{ type: 'object' }, { type: 'null' }] },
    emitted_fact_refs: { type: 'array', items: { type: 'string' } },
  },
} as const

/** Host agent-loop cap. Kernel default is 10; 4 matches a typical independent
 * read fan-out (catalog + state + plan + search) without saturating the
 * Python invoke bridge or exploding the tool-result pruner window. */
export const DEFAULT_CAD_MAX_PARALLEL_TOOL_CALLS = 4

export const EXECUTION_PARALLEL = 'parallel'
export const EXECUTION_EXCLUSIVE = 'exclusive'
export type ExecutionMode = typeof EXECUTION_PARALLEL | typeof EXECUTION_EXCLUSIVE

export interface CapabilityRow {
  capability_id: string
  purpose: string
  enabled: boolean
  disposition: string
  input_schema: unknown
  output_schema: unknown
  l2_hint: string
  timeout_seconds: number
  read_only: boolean
  idempotent: boolean
  concurrency: string
  risk_class: string
  concurrency_safe: boolean
}

export interface SkipRecord {
  id: string
  reason: string
}

export interface SelectResult {
  selected: CapabilityRow[]
  skipped: SkipRecord[]
  forceConstitution: boolean
}

export function isNeverRegister(name: string): boolean {
  const folded = String(name || '').trim().toLowerCase()
  if (folded === '') return true
  if (NEVER_EXACT.has(folded)) return true
  if (folded.includes('commit')) return true
  for (const prefix of NEVER_PREFIXES) {
    if (folded.startsWith(prefix)) return true
  }
  for (const segment of folded.split(/[._/-]/)) {
    if (NEVER_SEGMENTS.has(segment)) return true
  }
  return false
}

/** Wire name for a capability id. DeepSeek and other strict providers only accept [A-Za-z0-9_-]. */
export function sanitizeToolName(capabilityId: string): string {
  return String(capabilityId).replace(/[^A-Za-z0-9_-]/g, '_')
}

export interface WireNameCollision {
  name: string
  kept: string
  dropped: string[]
}

export interface WireNamePlan {
  /** Wire name → dotted capability id. */
  wireNames: Record<string, string>
  collisions: WireNameCollision[]
}

/**
 * Single underscores cannot be reversed (ui_show_sheet could come from several
 * dotted ids), so the map is built forward and the first id per name wins.
 */
export function planWireNames(capabilityIds: readonly string[]): WireNamePlan {
  const wireNames: Record<string, string> = {}
  const dropped = new Map<string, string[]>()
  for (const id of capabilityIds) {
    const name = sanitizeToolName(id)
    if (!Object.hasOwn(wireNames, name)) {
      wireNames[name] = id
      continue
    }
    dropped.set(name, [...(dropped.get(name) ?? []), id])
  }
  return {
    wireNames,
    collisions: [...dropped].map(([name, ids]) => ({ name, kept: wireNames[name], dropped: ids })),
  }
}

/**
 * Rewrites registered dotted ids in model-facing text to their wire names.
 * Unregistered ids are left alone: the model cannot call them in either form.
 */
export function createIdRewriter(wireNames: Record<string, string>): (text: string) => string {
  const nameById = new Map<string, string>()
  for (const [name, id] of Object.entries(wireNames)) {
    if (name !== id) nameById.set(id, name)
  }
  if (nameById.size === 0) return (text) => text
  const alternation = [...nameById.keys()]
    .sort((left, right) => right.length - left.length)
    .map((id) => id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    .join('|')
  const pattern = new RegExp(`(?<![A-Za-z0-9_.-])(?:${alternation})(?![A-Za-z0-9_-]|\\.[A-Za-z0-9_])`, 'g')
  return (text) => text.replace(pattern, (id) => nameById.get(id) ?? id)
}

export function loadJsonIds(path: string, key: string, fallback: readonly string[]): string[] {
  try {
    const parsed = JSON.parse(readFileSync(path, 'utf8')) as Record<string, unknown>
    const value = parsed[key]
    if (!Array.isArray(value)) return [...fallback]
    const ids = value.filter((item): item is string => typeof item === 'string' && item !== '')
    return ids.length > 0 ? ids : [...fallback]
  } catch {
    return [...fallback]
  }
}

export function loadConstitutionIds(repoRoot: string): string[] {
  return loadJsonIds(
    join(repoRoot, 'cdm_ir', 'skills', 'specs', 'constitution.grounded.json'),
    'allowed_capabilities',
    CONSTITUTION_CAPABILITY_IDS,
  )
}

export function loadAxisAnalysisIds(repoRoot: string): string[] {
  return loadJsonIds(
    join(repoRoot, 'cdm_ir', 'skills', 'specs', 'task.axis_analysis.json'),
    'allowed_capabilities',
    AXIS_ANALYSIS_CAPABILITY_IDS,
  )
}

function resolvePointer(root: Record<string, unknown>, ref: string): unknown {
  if (!ref.startsWith('#/')) return undefined
  let current: unknown = root
  for (const part of ref.slice(2).split('/')) {
    if (current === null || typeof current !== 'object' || Array.isArray(current)) return undefined
    current = (current as Record<string, unknown>)[part]
  }
  return current
}

function inferScalarType(value: unknown): string | undefined {
  if (value === null) return 'null'
  if (typeof value === 'boolean') return 'boolean'
  if (typeof value === 'string') return 'string'
  if (typeof value === 'number' && Number.isFinite(value)) {
    return Number.isInteger(value) ? 'integer' : 'number'
  }
  return undefined
}

function projectNode(
  raw: unknown,
  root: Record<string, unknown>,
  seen: Set<string>,
): Record<string, unknown> {
  if (raw === null || raw === undefined || typeof raw !== 'object' || Array.isArray(raw)) {
    return { type: 'object' }
  }
  const input = raw as Record<string, unknown>
  if (typeof input.$ref === 'string') {
    if (seen.has(input.$ref)) return { type: 'object' }
    const target = resolvePointer(root, input.$ref)
    if (target && typeof target === 'object' && !Array.isArray(target)) {
      const next = new Set(seen)
      next.add(input.$ref)
      return projectNode(target, root, next)
    }
    return { type: 'object' }
  }

  const out: Record<string, unknown> = {}
  const typeValue = input.type
  if (Array.isArray(typeValue)) {
    const branches = typeValue
      .filter((item): item is string => typeof item === 'string')
      .map((item) => ({ type: item }))
    if (branches.length >= 2) {
      out.oneOf = branches
      return out
    }
    if (branches.length === 1) out.type = branches[0].type
  } else if (typeof typeValue === 'string') {
    out.type = typeValue
  }

  for (const key of Object.keys(input)) {
    if (!KEEP.has(key) || key === 'type') continue
    const value = input[key]
    if (key === 'properties' && value && typeof value === 'object' && !Array.isArray(value)) {
      const props: Record<string, unknown> = {}
      for (const [name, child] of Object.entries(value as Record<string, unknown>)) {
        props[name] = projectNode(child, root, seen)
      }
      out.properties = props
    } else if (key === 'items' && value && typeof value === 'object' && !Array.isArray(value)) {
      out.items = projectNode(value, root, seen)
    } else if (key === 'oneOf' && Array.isArray(value)) {
      const branches = value
        .filter((item) => item && typeof item === 'object' && !Array.isArray(item))
        .map((item) => projectNode(item, root, seen))
      if (branches.length >= 2) out.oneOf = branches
    } else if (key === 'additionalProperties' && typeof value === 'boolean') {
      out.additionalProperties = value
    } else if (key === 'required' && Array.isArray(value)) {
      out.required = value.filter((item): item is string => typeof item === 'string')
    } else if (key === 'enum' && Array.isArray(value)) {
      out.enum = value
    } else if (key === 'const' || key === 'description' || key === 'title' || key === 'default' || key === 'examples') {
      out[key] = value
    }
  }

  if (out.oneOf !== undefined && out.type !== undefined) {
    delete out.type
  }

  if (out.type === undefined && out.oneOf === undefined && out.properties !== undefined) {
    out.type = 'object'
  }

  if (out.type === undefined && out.oneOf === undefined && Array.isArray(out.enum)) {
    const types = [...new Set((out.enum as unknown[]).map(inferScalarType).filter((item): item is string => item !== undefined))]
    if (types.length === 1) out.type = types[0]
    else if (types.length >= 2) {
      const grouped = types.map((type) => ({
        type,
        enum: (out.enum as unknown[]).filter((item) => inferScalarType(item) === type),
      }))
      return { oneOf: grouped }
    }
  }

  if (out.type === undefined && out.oneOf === undefined && out.const !== undefined) {
    const inferred = inferScalarType(out.const)
    if (inferred) out.type = inferred
  }

  if (out.type === 'object' && Array.isArray(out.required) && out.properties && typeof out.properties === 'object') {
    const declared = out.properties as Record<string, unknown>
    out.required = (out.required as string[]).filter((name) => Object.hasOwn(declared, name))
    if ((out.required as string[]).length === 0) delete out.required
  }

  if (out.type === undefined && out.oneOf === undefined && out.properties === undefined && out.enum === undefined) {
    return { type: 'object' }
  }
  return out
}

/**
 * Project a capability JSON Schema onto the dsh rc.5 enforced subset.
 * Drops $schema / minLength / uniqueItems / prefixItems / type arrays / $ref (resolved).
 */
export function projectJsonSchema(raw: unknown): Record<string, unknown> {
  if (raw === null || raw === undefined || typeof raw !== 'object' || Array.isArray(raw)) {
    return { type: 'object' }
  }
  return projectNode(raw, raw as Record<string, unknown>, new Set())
}

export function strippedKeywordList(): readonly string[] {
  return STRIP_KEYWORDS
}

export function describeTool(purpose: string, hint: string): string {
  const text = purpose.trim()
  const extra = hint.trim()
  return extra === '' ? text : `${text}\n\n${extra}`
}

/** Strict true only. Strings / 1 / missing / throws → not true (fail-closed). */
export function isStrictTrue(value: unknown): boolean {
  return value === true
}

export function concurrencySuggestion(value: unknown): string {
  if (value === undefined || value === null || value === '') return ''
  if (typeof value !== 'string') return 'invalid'
  const folded = value.trim().toLowerCase()
  if (folded === EXECUTION_PARALLEL || folded === EXECUTION_EXCLUSIVE) return folded
  return 'invalid'
}

/**
 * First-wave scheduler class. Parallel only when read_only and idempotent
 * are strict true. An explicit concurrency hint may only tighten to exclusive.
 * Missing fields, illegal values, and throws fail closed to exclusive.
 */
export function classifyExecutionMode(row: {
  read_only?: unknown
  idempotent?: unknown
  concurrency?: unknown
}): ExecutionMode {
  try {
    if (!isStrictTrue(row.read_only) || !isStrictTrue(row.idempotent)) {
      return EXECUTION_EXCLUSIVE
    }
    const hint = concurrencySuggestion(row.concurrency)
    if (hint === '' || hint === EXECUTION_PARALLEL) return EXECUTION_PARALLEL
    return EXECUTION_EXCLUSIVE
  } catch {
    return EXECUTION_EXCLUSIVE
  }
}

export function concurrencySafeClassifier(row: CapabilityRow): (() => true) | undefined {
  if (classifyExecutionMode(row) !== EXECUTION_PARALLEL) return undefined
  return () => true
}

function finalizeConcurrency(row: Omit<CapabilityRow, 'concurrency_safe'> & {
  concurrency_safe?: boolean
}): CapabilityRow {
  return {
    ...row,
    concurrency_safe: classifyExecutionMode(row) === EXECUTION_PARALLEL,
  }
}

export function inferDisposition(capabilityId: string): string {
  if (isNeverRegister(capabilityId)) {
    if (capabilityId.startsWith('deterministic.')) return 'internal'
    if (capabilityId === 'extract.parser_pack_ground' || capabilityId === 'compute.ground_index') {
      return 'admin'
    }
    return 'internal'
  }
  return 'llm'
}

export function normalizeCapabilityRow(raw: Record<string, unknown>): CapabilityRow | null {
  const id = typeof raw.capability_id === 'string' && raw.capability_id !== ''
    ? raw.capability_id
    : typeof raw.id === 'string' && raw.id !== ''
      ? raw.id
      : ''
  if (id === '') return null
  const timeout = Number(raw.timeout_seconds)
  const risk = typeof raw.risk_class === 'string' && raw.risk_class !== ''
    ? raw.risk_class
    : typeof raw.risk === 'string' ? raw.risk : ''
  return finalizeConcurrency({
    capability_id: id,
    purpose: typeof raw.purpose === 'string' ? raw.purpose : '',
    enabled: Boolean(raw.enabled),
    disposition: typeof raw.disposition === 'string' && raw.disposition !== ''
      ? raw.disposition
      : inferDisposition(id),
    input_schema: raw.input_schema ?? raw.inputSchema,
    output_schema: raw.output_schema ?? raw.outputSchema,
    l2_hint: typeof raw.l2_hint === 'string' ? raw.l2_hint : typeof raw.l2Hint === 'string' ? raw.l2Hint : '',
    timeout_seconds: Number.isFinite(timeout) && timeout > 0 ? timeout : 30,
    read_only: isStrictTrue(raw.read_only) || isStrictTrue(raw.readOnly),
    idempotent: isStrictTrue(raw.idempotent),
    concurrency: concurrencySuggestion(raw.concurrency),
    risk_class: risk,
  })
}

export function mergeCapabilityRows(
  primary: Record<string, unknown>[],
  fallback: Record<string, unknown>[],
): CapabilityRow[] {
  const dump = new Map<string, CapabilityRow>()
  for (const raw of fallback) {
    const row = normalizeCapabilityRow(raw)
    if (row) dump.set(row.capability_id, row)
  }
  const seen = new Set<string>()
  const out: CapabilityRow[] = []
  for (const raw of primary) {
    const live = normalizeCapabilityRow(raw)
    if (!live) continue
    const extra = dump.get(live.capability_id)
    out.push(finalizeConcurrency({
      capability_id: live.capability_id,
      purpose: live.purpose || extra?.purpose || '',
      enabled: live.enabled,
      disposition: typeof raw.disposition === 'string' && raw.disposition !== ''
        ? live.disposition
        : extra?.disposition || live.disposition,
      input_schema: live.input_schema ?? extra?.input_schema,
      output_schema: live.output_schema ?? extra?.output_schema,
      l2_hint: live.l2_hint || extra?.l2_hint || '',
      timeout_seconds: typeof raw.timeout_seconds === 'number' ? live.timeout_seconds : extra?.timeout_seconds ?? live.timeout_seconds,
      read_only: raw.read_only !== undefined || raw.readOnly !== undefined
        ? live.read_only
        : extra?.read_only ?? live.read_only,
      idempotent: raw.idempotent !== undefined
        ? live.idempotent
        : extra?.idempotent ?? live.idempotent,
      concurrency: raw.concurrency !== undefined
        ? live.concurrency
        : extra?.concurrency ?? live.concurrency,
      risk_class: live.risk_class || extra?.risk_class || '',
    }))
    seen.add(live.capability_id)
  }
  for (const [id, row] of dump) {
    if (!seen.has(id)) out.push(row)
  }
  return out
}

export function httpHasB2Schema(rows: Record<string, unknown>[]): boolean {
  return rows.some((row) => {
    const id = typeof row.capability_id === 'string' && row.capability_id !== ''
      ? row.capability_id
      : typeof row.id === 'string' && row.id !== ''
        ? row.id
        : ''
    const disposition = String(row.disposition ?? '')
    const hasInput = row.input_schema !== undefined || row.inputSchema !== undefined
    const hasOutput = row.output_schema !== undefined || row.outputSchema !== undefined
    return id !== ''
      && typeof row.purpose === 'string'
      && typeof row.enabled === 'boolean'
      && disposition !== ''
      && hasInput
      && hasOutput
  })
}

export function shouldForceConstitution(httpReady: boolean, env: NodeJS.ProcessEnv = process.env): boolean {
  const flag = env.CDM_CAD_TOOLS_FORCE_CONSTITUTION
  if (flag === '1' || flag === 'true') return true
  if (flag === '0' || flag === 'false') return false
  return !httpReady
}

export function selectLlmTools(
  rows: CapabilityRow[],
  options: {
    constitutionIds?: readonly string[]
    forceConstitution?: boolean
  } = {},
): SelectResult {
  const constitution = new Set(options.constitutionIds ?? CONSTITUTION_CAPABILITY_IDS)
  const forceConstitution = Boolean(options.forceConstitution)
  const selected: CapabilityRow[] = []
  const skipped: SkipRecord[] = []
  for (const row of rows) {
    const id = row.capability_id
    if (isNeverRegister(id)) {
      skipped.push({ id, reason: 'never_register' })
      continue
    }
    if (!constitution.has(id)) {
      skipped.push({ id, reason: 'not_in_constitution' })
      continue
    }
    if (row.disposition !== 'llm') {
      skipped.push({ id, reason: `disposition:${row.disposition}` })
      continue
    }
    // Contract §7 P2: register the llm set including enabled=false stubs.
    // Invoke returns not_enabled; do not skip stubs at registration time.
    selected.push(row)
  }
  selected.sort((left, right) => left.capability_id.localeCompare(right.capability_id))
  return { selected, skipped, forceConstitution }
}

/** Intended-visible names in wire form, comparable with `tools.schemas()` names. */
export function restrictAllowList(
  registered: readonly string[],
  _preset: string = 'drawing',
  _axisIds: readonly string[] = AXIS_ANALYSIS_CAPABILITY_IDS,
): string[] {
  const merged = new Set(registered.filter((id) => !isNeverRegister(id)).map(sanitizeToolName))
  for (const id of DRAWING_NATIVE_TOOL_IDS) merged.add(id)
  return [...merged].sort((left, right) => left.localeCompare(right))
}
