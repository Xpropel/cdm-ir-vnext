/**
 * Render the desktop canvas state as runtime-context text.
 *
 * The pick chip lives on screen only, so a turn like 「这个对象的参数是什么」
 * reaches the model with no referent and it asks the user back instead of
 * reading the selection. The same blind spot lets it answer an *empty*
 * canvas with invented axis parameters. Both are the absence of one fact —
 * what is selected right now — so the snapshot states it either way.
 */

export interface UiActiveObject {
  object_id?: unknown
  drawing_id?: unknown
  handle?: unknown
  kind?: unknown
  label?: unknown
  bbox?: unknown
  scene_object_id?: unknown
  building_object_ids?: unknown
}

export interface UiSelectionRegion {
  bbox?: unknown
  drawing_id?: unknown
  object_count?: unknown
}

export interface UiState {
  drawing_id?: unknown
  view_mode?: unknown
  sheet_title?: unknown
  active_object?: UiActiveObject | null
  selection_region?: UiSelectionRegion | null
}

/** Name under which the snapshot is attributed in the model's history. */
export const UI_STATE_CONTEXT_NAME = 'cdm:canvas-state'

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function bboxOf(value: unknown): string {
  if (!Array.isArray(value) || value.length !== 4) return ''
  const numbers = value.map((item) => Number(item))
  return numbers.every((item) => Number.isFinite(item)) ? numbers.join(',') : ''
}

/**
 * Field list for one picked entity, in the shape the resolve tool takes.
 * @param active - the active object from `/api/v1/ui/state`.
 * @returns `handle=… drawing_id=… kind=…`, or `''` when nothing identifies it.
 */
export function describeActiveObject(active: UiActiveObject | null | undefined): string {
  if (!active) return ''
  const fields: string[] = []
  const handle = text(active.handle)
  const drawing = text(active.drawing_id)
  const label = text(active.label)
  const scene = text(active.scene_object_id)
  const building = Array.isArray(active.building_object_ids)
    ? active.building_object_ids.map(text).filter((item) => item !== '')
    : []
  // The bbox is passed through unrounded: resolve ranks by fit and a rounded
  // degenerate box has matched the wrong axis before.
  const bbox = bboxOf(active.bbox)
  if (handle) fields.push(`handle=${handle}`)
  if (drawing) fields.push(`drawing_id=${drawing}`)
  if (text(active.kind)) fields.push(`kind=${text(active.kind)}`)
  if (label) fields.push(`label=${label}`)
  if (scene) fields.push(`scene_object_id=${scene}`)
  if (building.length > 0) fields.push(`building_object_id=${building[0]}`)
  if (bbox) fields.push(`bbox=${bbox}`)
  return fields.join(' ')
}

function describeRegion(region: UiSelectionRegion | null | undefined): string {
  if (!region) return ''
  const fields: string[] = []
  const drawing = text(region.drawing_id)
  const bbox = bboxOf(region.bbox)
  const count = Number(region.object_count)
  if (drawing) fields.push(`drawing_id=${drawing}`)
  if (bbox) fields.push(`bbox=${bbox}`)
  if (Number.isFinite(count) && count > 0) fields.push(`object_count=${String(count)}`)
  return fields.join(' ')
}

function whereLine(state: UiState): string {
  const drawing = text(state.drawing_id)
  const title = text(state.sheet_title)
  const mode = text(state.view_mode)
  const parts: string[] = []
  if (drawing) parts.push(title ? `当前图纸 drawing_id=${drawing}（${title}）` : `当前图纸 drawing_id=${drawing}`)
  if (mode) parts.push(`视图 ${mode}`)
  return parts.join('，')
}

/**
 * The model-facing snapshot of what the user is looking at and has picked.
 * @param state - the `/api/v1/ui/state` result, or `null` when unreadable.
 * @returns snapshot text, or `''` when the canvas says nothing worth stating.
 */
export function renderUiStateSnapshot(state: UiState | null | undefined): string {
  if (!state) return ''
  const where = whereLine(state)
  const pick = describeActiveObject(state.active_object)
  const region = describeRegion(state.selection_region)
  const lines: string[] = []
  if (where) lines.push(`【画布实时状态】${where}。`)

  if (pick || region) {
    if (pick) lines.push(`已点选图元：${pick}。`)
    if (region) lines.push(`已框选区域：${region}。`)
    lines.push(
      '用户这一轮说的「这个 / 这条 / 该对象 / 当前选中 / 刚点的」指的就是上面这个对象，'
      + 'referent 已经确定，禁止反问用户指的是哪一个。要报它的参数就用上面的字段调 '
      + 'ui.selection.resolve，按返回的 preview 作答；轴线是 ground_fact，没有卡片，不要调 view.object.card。',
    )
  } else {
    lines.push('当前没有点选任何图元：active_object 为空，selection_region 也为空。')
    lines.push(
      '用户若问「当前选中的对象 / 这条轴线」，只能如实说明画布上还没有选中任何对象、请先在图上点选，'
      + '禁止给出轴号、方向、定位坐标、间距等任何具体参数，也禁止改用整张轴网或某条默认轴线来充当选中结果。',
    )
  }
  lines.push('以上只是背景事实。若这一轮问的是施工方案，仍按方案硬规则走 plan.*，不要因为有选中对象就改走图元链路。')
  return lines.length > 0 ? lines.join('\n') : ''
}
