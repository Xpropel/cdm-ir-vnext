// What the showcase features work out without a browser (shower3d-stage.js): the storeys of the
// switcher with their elevation ranges, the axis grid from the members' grid anchors, the
// storey a drawing shows, the construction sequence of the growth animation, the guided tour.
// Run: node --test tests/shower3d_viewer/*.test.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const ASSETS = join(dirname(fileURLToPath(import.meta.url)), '../../cdm_ir/preview/assets/shower3d')
const Stage = require(join(ASSETS, 'shower3d-stage.js'))

const STOREYS = ['storey:el-3.100', 'storey:el-0.050', 'storey:el4.150', 'storey:el7.750'].map((id) => ({ id, label: id.slice(7) }))

test('a storey is named by the elevation range it spans', () => {
  assert.equal(Stage.storeyElevation('storey:el-3.100'), -3.1)
  assert.equal(Stage.storeyElevation('storey:el4.150'), 4.15)
  assert.equal(Stage.storeyElevation('band:7.75'), 7.75)
  assert.equal(Stage.storeyElevation('storey:F02'), null)
  assert.equal(Stage.formatLevel(4.15), '4.150')
  assert.equal(Stage.formatLevel(-0.05), '-0.050')
  assert.equal(Stage.formatLevel(-0.0001), '0.000')

  // the viewer's list may come in any order; the switcher's runs from the lowest storey up
  const shuffled = [STOREYS[2], STOREYS[0], STOREYS[3], STOREYS[1]]
  const levels = Stage.storeyLevels(shuffled, [
    { storeys: ['storey:el-3.100'], family: 'raft', top_m: -2.5 },
    { storeys: ['storey:el-3.100', 'storey:el-0.050'], family: 'column', top_m: 4.15 },
    { storeys: ['storey:el7.750'], family: 'beam', top_m: 11.5 },
  ])
  assert.deepEqual(levels.map((level) => level.name), ['-3.100～-0.050', '-0.050～4.150', '4.150～7.750', '7.750 以上'])
  assert.deepEqual(levels.map((level) => level.short), ['-3.100', '-0.050', '4.150', '7.750'])
  assert.deepEqual(levels.map((level) => level.index), [1, 3, 0, 2], 'index is the position in the list the viewer gave')
  assert.deepEqual(levels.map((level) => level.foundation), [true, false, false, false])
  assert.equal(levels[2].low_m, 4.15)
  assert.equal(levels[2].high_m, 7.75)
  assert.equal(levels[3].high_m, null, 'the topmost storey is open-ended: the scene does not say where it stops')
  assert.equal(levels[3].top_m, 11.5)
})

test('storeys the scene names without an elevation keep their label and come first', () => {
  const levels = Stage.storeyLevels([{ id: 'storey:el4.150', label: 'el4.150' }, { id: 'storey:F02', label: 'F02' }], [])
  assert.deepEqual(levels.map((level) => [level.id, level.name, level.low_m]), [['storey:F02', 'F02', null], ['storey:el4.150', '4.150 以上', 4.15]])
  assert.deepEqual(Stage.storeyLevels([], []), [])
  assert.deepEqual(Stage.storeyLevels(null), [])
})

test('elevation bands of a scene without storey references are ranges too', () => {
  const levels = Stage.storeyLevels([{ id: 'band:3', label: '≤ 3.00', low: -Infinity, high: 3 }, { id: 'band:6', label: '≤ 6.00', low: 3, high: 6 }], [])
  assert.deepEqual(levels.map((level) => level.name), ['3.000 以下', '3.000～6.000'])
})

const column = (id, grid, offset, origin, extra = {}) => ({
  scene_object_id: id, solid_type: 'column',
  geometry: Object.assign({ kind: 'point_profile_extrusion', origin, frame_id: 'frame:main' }, extra.geometry || {}),
  display: Object.assign({ family: 'column', params: { drawn_grid: grid, drawn_grid_offset_mm: offset } }, extra.display || {}),
})

test('the axis grid is where the columns say their grid lines are', () => {
  const grid = Stage.gridAxes([
    column('a', '1/A', [0, 0], [0, 0]),
    column('b', '2/A', [110, -50], [8.43, -0.05]),
    column('c', '2/B', [110, 0], [8.43, 8]),
    column('d', '1/B', [0, 100], [0, 8.1]),
    // an anchor in the other spelling
    { scene_object_id: 'e', geometry: { origin: [18.42, 8.2], frame_id: 'frame:main' }, display: { anchor: '3/B+200' } },
    // a member of a detached frame, drawn shifted for display: its axes are not the building's
    column('x', '1/A', [0, 0], [97.34, 0], { geometry: { frame_id: 'frame:annex', display_offset_m: [97.34, 0] } }),
    // members that name no axis
    { scene_object_id: 'f', geometry: { origin: [1, 1], frame_id: 'frame:main' }, display: { anchor: '@3600' } },
    { scene_object_id: 'g', geometry: { origin: [1, 1], frame_id: 'frame:main' }, display: {} },
  ])
  assert.deepEqual(grid.x.map((axis) => [axis.label, axis.at_m]), [['1', 0], ['2', 8.32], ['3', 18.42]])
  assert.deepEqual(grid.y.map((axis) => [axis.label, axis.at_m]), [['A', 0], ['B', 8]])
  assert.equal(grid.x[1].members, 2)
  assert.equal(grid.basis, 'column_grid_anchor')
  assert.equal(grid.frame, 'frame:main')
  // nothing is invented for a scene whose members name no axes
  assert.deepEqual(Stage.gridAxes([{ geometry: { origin: [0, 0] }, display: {} }]).x, [])
  assert.deepEqual(Stage.gridAxes([]).y, [])
  assert.deepEqual(Stage.gridAxes(null).x, [])
})

test('grid anchors are parsed, and anything else is left alone', () => {
  assert.deepEqual(Stage.parseAnchor('3+110/E-50'), { x: '3', dx: 110, y: 'E', dy: -50 })
  assert.deepEqual(Stage.parseAnchor('10/G'), { x: '10', dx: 0, y: 'G', dy: 0 })
  assert.equal(Stage.parseAnchor('@3600'), null)
  assert.equal(Stage.parseAnchor('1~2/A'), null)
  assert.equal(Stage.parseAnchor(''), null)
  assert.equal(Stage.parseAnchor(null), null)
})

test('a drawing belongs to the storey that holds most of the members read from it', () => {
  const order = STOREYS.map((storey) => storey.id)
  const members = [
    ...Array.from({ length: 6 }, () => ({ storeys: ['storey:el4.150'], drawings: ['S-20'] })),
    { storeys: ['storey:el7.750'], drawings: ['S-20'] },
    // a column sheet spans storeys: its members list all of them
    ...Array.from({ length: 4 }, () => ({ storeys: ['storey:el-0.050', 'storey:el4.150'], drawings: ['S-10'] })),
    { storeys: ['storey:el-3.100'], drawings: ['S-01'] },
  ]
  assert.deepEqual(Stage.storeyOfDrawing(members, 'S-20', order), { storey: 'storey:el4.150', count: 6, cited: 7, share: 6 / 7 })
  assert.equal(Stage.storeyOfDrawing(members, 'S-10', order).storey, 'storey:el-0.050', 'a tie goes to the lower storey')
  assert.equal(Stage.storeyOfDrawing(members, 'S-01', order), null, 'one member is not enough to say')
  assert.equal(Stage.storeyOfDrawing(members, 'S-01', order, 1).storey, 'storey:el-3.100')
  assert.equal(Stage.storeyOfDrawing(members, 'S-99', order), null)
  assert.equal(Stage.storeyOfDrawing(members, '', order), null)
  assert.equal(Stage.storeyOfDrawing(null, 'S-20', order), null)
})

test('the building grows in construction order: foundation, then floor by floor columns, beams, slabs', () => {
  const levels = [-0.05, 4.15, 7.75]
  const items = [
    { family: 'slab', group: 'structure', z0: 4.03, z1: 4.15, x: 5, y: 5 },          // 0
    { family: 'beam', group: 'structure', z0: 3.45, z1: 4.15, x: 5, y: 0 },          // 1
    { family: 'column', group: 'structure', z0: -0.05, z1: 4.15, x: 0, y: 0 },       // 2
    { family: 'raft', group: 'foundation', z0: -3.1, z1: -2.5, x: 10, y: 10 },       // 3
    { family: 'footing', group: 'foundation', z0: -3.1, z1: -2.3, x: 0, y: 0 },      // 4
    { family: 'column', group: 'structure', z0: -2.5, z1: -0.05, x: 0, y: 0 },       // 5
    { family: 'column', group: 'structure', z0: 4.15, z1: 7.75, x: 0, y: 0 },        // 6
    { family: 'beam', group: 'structure', z0: 7.05, z1: 7.75, x: 5, y: 0 },          // 7
    { family: 'stair', group: 'stair', z0: 2.1, z1: 4.15, x: 9, y: 9 },              // 8
    { family: 'column', group: 'structure', z0: -0.05, z1: 4.15, x: 8, y: 0 },       // 9
    { family: 'slab', group: 'structure', z0: NaN, z1: NaN, x: 0, y: 0 },            // 10: no elevations
  ]
  const sequence = Stage.constructionSequence(items, levels)
  const at = Array.from(sequence.at)
  assert.equal(at.length, items.length)
  at.forEach((time) => assert.ok(time >= 0 && time < 1))
  // raft before the footing on it, both before the columns that stand on them
  assert.ok(at[3] < at[4] && at[4] < at[5])
  // floor 4.150: the columns up to it, then its beam, its slab, its stair
  assert.ok(at[5] < at[2] && at[2] < at[1] && at[1] < at[0] && at[0] < at[8])
  // the two columns of one stage follow each other across the plan
  assert.ok(at[2] < at[9] && at[9] < at[1])
  // then the next floor
  assert.ok(at[8] < at[6] && at[6] < at[7])
  assert.equal(at[10], 0)

  assert.deepEqual(sequence.stages.map((stage) => stage.label), [
    '基础', '柱墙 · 至 -0.050', '柱墙 · 至 4.150', '梁 · 4.150', '板 · 4.150', '楼梯 · 4.150', '柱墙 · 至 7.750', '梁 · 7.750'])
  assert.equal(sequence.stages[0].t0, 0)
  assert.ok(Math.abs(sequence.stages[sequence.stages.length - 1].t1 - 1) < 1e-9)
  sequence.stages.forEach((stage, index) => {
    assert.ok(stage.t1 > stage.t0)
    if (index) assert.ok(Math.abs(stage.t0 - sequence.stages[index - 1].t1) < 1e-9, 'stages follow each other without a gap')
  })
  assert.equal(sequence.stages.reduce((sum, stage) => sum + stage.count, 0), 10)
  // every member appears inside its stage (times are 32-bit floats: allow for the rounding)
  const stageOf = (index) => sequence.stages.find((stage) => at[index] >= stage.t0 - 1e-6 && at[index] < stage.t1 - 1e-6)
  assert.equal(stageOf(3).phase, 'foundation')
  assert.equal(stageOf(1).label, '梁 · 4.150')
  assert.equal(Stage.stageAt(sequence.stages, at[7] + 1e-4).label, '梁 · 7.750')
  assert.equal(Stage.stageAt(sequence.stages, 0).label, '基础')
  assert.equal(Stage.stageAt([], 0.5), null)

  // a large floor does not take the whole show
  const many = Array.from({ length: 400 }, (_, index) => ({ family: 'slab', group: 'structure', z0: 4.03, z1: 4.15, x: index, y: 0 }))
  const uneven = Stage.constructionSequence([{ family: 'raft', group: 'foundation', z0: -3, z1: -2.5, x: 0, y: 0 }, ...many], levels)
  const [raft, slabs] = uneven.stages
  assert.ok((slabs.t1 - slabs.t0) / (raft.t1 - raft.t0) < 10)

  assert.equal(Stage.phaseOf('wall_column'), 'vertical')
  assert.equal(Stage.phaseOf('sump'), 'foundation')
  assert.equal(Stage.phaseOf('post_pour_strip', 'post_pour'), 'slab')
  assert.deepEqual(Stage.constructionSequence([], levels).stages, [])
})

test('the guided tour is one clock: grow, orbit, explode, fly, hold', () => {
  const plan = Stage.tourPlan()
  assert.deepEqual(plan.segments.map((segment) => segment.id), ['grow', 'orbit', 'explode', 'fly', 'hold'])
  assert.equal(plan.segments[0].t0, 0)
  assert.ok(Math.abs(plan.duration - plan.segments[plan.segments.length - 1].t1) < 1e-9)
  assert.deepEqual(Stage.tourAt(plan, 0), { id: 'grow', index: 0, k: 0 })
  assert.equal(Stage.tourAt(plan, plan.segments[1].t0 + 0.001).id, 'orbit')
  assert.equal(Stage.tourAt(plan, plan.duration + 5).id, 'hold')
  assert.equal(Stage.tourAt(plan, plan.duration + 5).k, 1)
  assert.equal(Stage.tourAt(plan, -3).k, 0)
  const half = Stage.tourAt(plan, (plan.segments[2].t0 + plan.segments[2].t1) / 2)
  assert.equal(half.id, 'explode')
  assert.ok(Math.abs(half.k - 0.5) < 1e-9)

  // a segment of length 0 is dropped (no member with a finding to fly to)
  const short = Stage.tourPlan({ fly: 0, hold: 2, grow: 4 })
  assert.deepEqual(short.segments.map((segment) => segment.id), ['grow', 'orbit', 'explode', 'hold'])
  assert.equal(short.segments[0].t1, 4)
  assert.equal(Stage.tourAt({ segments: [], duration: 0 }, 1), null)

  assert.equal(Stage.smooth(0), 0)
  assert.equal(Stage.smooth(1), 1)
  assert.equal(Stage.smooth(0.5), 0.5)
  assert.equal(Stage.smooth(-2), 0)
  assert.equal(Stage.smooth(7), 1)
})

test('the page ships the stage module and the showcase controls the script drives', () => {
  const html = readFileSync(join(ASSETS, 'index.html'), 'utf8')
  const app = readFileSync(join(ASSETS, 'shower3d.js'), 'utf8')
  assert.ok(html.includes('assets/shower3d-stage.js'))
  for (const id of ['storey-rail', 'stage-banner', 'timeline', 'grow-range', 'grow-play', 'grow-speed', 'tour-caption', 'look-switch',
    'fx-toggle', 'qa-toggle', 'grid-toggle', 'explode-range', 'grow-button', 'tour-button', 'shot-button']) {
    assert.ok(new RegExp(`\\sid="${id}"`).test(html), `index.html has #${id}`)
  }
  // noise control: review pins on, assembly dots (quality-check mode) off, effects on by default
  assert.match(html, /<input id="finding-toggle" type="checkbox" checked>/)
  assert.match(html, /<input id="qa-toggle" type="checkbox">/)
  assert.match(html, /<input id="fx-toggle" type="checkbox" checked>/)
  // the palette of the structural look is the default; the category colours are the other choice
  assert.match(html, /data-look="structural" aria-pressed="true"/)
  assert.match(html, /data-look="category" aria-pressed="false"/)
  // host messages and QA hooks other programs rely on
  for (const needle of ['action === "storey"', '"cdm-shower3d-storey"', '"cdm-shower3d-screenshot"', 'goStorey:', 'growth: {', 'tour: {', 'capture:']) {
    assert.ok(app.includes(needle), `shower3d.js keeps ${needle}`)
  }
})
