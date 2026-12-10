// The component info card: field mapping from a scene object, tolerance of missing fields, the
// jump back to the 2D drawing, findings and search.
// Run: node --test tests/shower3d_viewer/*.test.mjs
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(import.meta.url)
const Card = require('../../cdm_ir/preview/assets/shower3d/shower3d-card.js')

// A beam the way the scene builder writes a component card.
const beam = () => ({
  scene_object_id: 'cmp:beam:1', solid_type: 'beam', z_bottom_m: 3.15, z_top_m: 3.85, storey_refs: ['storey:F01'], building_object_ids: ['bo-9'],
  display: {
    label: 'KL1(10) 梁', mark: 'KL1(10)', family: 'beam', family_label: '梁', component_id: 'cmp:beam:1', type_id: 'type:beam:KL1',
    section: { b_mm: 300, h_mm: 700 }, material: { concrete: 'C30' }, params: {}, anchor: '1~2/A',
    vertical: {
      bottom: { symbol: 'elevation:+3.150', status: 'resolved', value_m: 3.15 },
      top: { symbol: 'level:基础顶面', status: 'unresolved', value_m: null, drawn_to_m: -0.05, note: '按图上可取的 -0.050 画到此处' },
    },
    source: {
      drawings: ['S-17 (S17)'], drawing_ids: ['S17'], view_keys: ['S17:plan'], handles: ['1A', '2B', '3C'], handles_total: 3, facts: ['fact:1'],
      tool: 'extract.beam', verification: 'model_verified', verification_label: '模型识别·代码已核对', corroborated_by: [],
    },
    relations: { frames_into: ['cmp:column:1', 'cmp:column:2'], supports: ['cmp:slab:1'] },
    issues: ['column_bottom_level: 基础顶面 未解'],
    review_findings: [{ finding_id: 'RF-1', title: '梁截面与方案不一致', severity: 'major', status: 'open' }],
  },
})
const field = (model, key) => model.fields.find((item) => item.key === key)

test('a full component card fills every field the owner listed', () => {
  const model = Card.cardModel(beam(), { labelOf: (id) => ({ 'cmp:column:1': 'KZ1 柱' }[id] || '') })
  assert.equal(model.title, 'KL1(10) 梁')
  assert.equal(model.family, 'beam')
  assert.equal(field(model, 'family').value, '梁')
  assert.equal(field(model, 'mark').value, 'KL1(10)')
  assert.equal(field(model, 'section').value, '300×700 mm')
  assert.equal(field(model, 'bottom').value, 'elevation:+3.150 = +3.150 m')
  assert.equal(field(model, 'anchor').value, '1~2/A')
  assert.equal(field(model, 'source_drawings').value, 'S-17 (S17)')
  assert.equal(field(model, 'handles').value, '1A 2B 3C')
  assert.equal(field(model, 'verification').value, '模型识别·代码已核对')
  assert.equal(field(model, 'review_findings').value, '梁截面与方案不一致')
  // relations name the other component when the scene knows it, and fall back to its id
  assert.equal(field(model, 'relations').value, '搭接到 KZ1 柱、cmp:column:2；支承 cmp:slab:1')
  assert.deepEqual(model.relations.map((item) => item.kind), ['frames_into', 'supports'])
  assert.deepEqual(model.source.drawings, [{ drawing_id: 'S17', label: 'S-17 (S17)' }])

  const complete = Card.cardCompleteness(model)
  assert.equal(complete.fields, Card.CARD_FIELDS.length)
  assert.equal(complete.present, Card.CARD_FIELDS.length)
  assert.deepEqual(complete.missing, [])
  for (const key of Card.CARD_FIELDS) assert.ok(field(model, key), `card has a row for ${key}`)
})

test('an elevation the drawings do not resolve is said so, with where the solid was drawn to', () => {
  const model = Card.cardModel(beam(), {})
  const top = field(model, 'top')
  assert.equal(top.value, 'level:基础顶面 = 未解，画到 −0.050 m')
  assert.equal(top.warn, true)
  assert.equal(top.note, '按图上可取的 -0.050 画到此处')
  assert.equal(field(model, 'bottom').warn, false)
})

test('findings attached to the object are split into review findings and assembly issues', () => {
  const model = Card.cardModel(beam(), { findings: [{ finding_id: 'HOST-1', title: '宿主下发', severity: 'minor' }] })
  assert.deepEqual(model.review_findings.map((item) => item.id), ['RF-1', 'HOST-1'])
  assert.deepEqual(model.assembly_issues.map((item) => [item.code, item.title]), [['column_bottom_level', '基础顶面 未解']])
  const plain = Card.normalizeFinding('没有代码的一句话', 'assembly', 3)
  assert.equal(plain.title, '没有代码的一句话')
  assert.equal(plain.code, '')
  assert.equal(Card.normalizeFinding('   ', 'assembly', 0), null)
  assert.equal(Card.normalizeFinding(null, 'review', 0), null)
})

test('a scene object without a component card still gets a card and nothing throws', () => {
  const bare = { scene_object_id: 'x1', solid_type: 'wall_leaf', z_bottom_m: 0, z_top_m: 3, evidence_refs: ['cad-entity:57C41:4B4AB', 'cad-entity:57C41:4B6C4', 'other:zzz'] }
  const model = Card.cardModel(bare, {})
  assert.equal(model.family, 'wall')
  assert.equal(field(model, 'family').value, '墙')
  assert.equal(field(model, 'bottom').value, '±0.000 m')
  assert.equal(field(model, 'top').value, '+3.000 m')
  // drawing and handles are read from the CAD evidence references
  assert.equal(field(model, 'source_drawings').value, '57C41')
  assert.equal(field(model, 'handles').value, '4B4AB 4B6C4')
  for (const key of ['mark', 'section', 'anchor', 'relations', 'verification', 'review_findings']) {
    assert.equal(field(model, key).present, false, `${key} has no data`)
  }
  assert.deepEqual(Card.cardCompleteness(model).missing, ['mark', 'section', 'anchor', 'relations', 'verification', 'review_findings'])

  for (const odd of [{}, { scene_object_id: 'n' }, { scene_object_id: 'd', display: null }, { scene_object_id: 'e', display: { source: 'S17', relations: [], section: 'oops', vertical: 7, review_findings: 'x' } }]) {
    const loose = Card.cardModel(odd, {})
    assert.equal(loose.fields.length, model.fields.length)
    assert.ok(typeof loose.title === 'string')
  }
})

test('the prototype scene shape (component_class, loose source) maps onto the same card', () => {
  const proto = { scene_object_id: 'proto:column:1', solid_type: 'column', component_class: 'wall_column', z_bottom_m: -2, z_top_m: 7.75, source: { fact: 'ground.column-instance', drawing_id: '57C41' }, display: { label: 'GBZ1', mark: 'GBZ1' } }
  const model = Card.cardModel(proto, {})
  assert.equal(model.family, 'wall_column')
  assert.equal(field(model, 'source_drawings').value, '57C41')
  assert.equal(field(model, 'mark').value, 'GBZ1')
})

test('family, colour and lead state', () => {
  assert.equal(Card.familyOf({ display: { family: 'raft' }, solid_type: 'slab' }), 'raft')
  assert.equal(Card.familyOf({ component_class: 'wall_column' }), 'wall_column')
  assert.equal(Card.familyOf({ solid_type: 'column' }), 'column')
  assert.equal(Card.familyOf({ solid_type: 'never-heard-of-it' }), 'other')
  assert.equal(Card.familyOf(null), 'other')
  const seen = new Set()
  for (const family of Card.FAMILIES) {
    assert.match(family.color, /^#[0-9a-f]{6}$/)
    assert.ok(family.label)
    seen.add(family.id)
  }
  for (const id of ['column', 'beam', 'slab', 'wall', 'wall_column', 'raft', 'footing', 'stair', 'other']) assert.ok(seen.has(id), id)
  assert.deepEqual(Card.hexToRgb('#e3a857'), [227, 168, 87])
  assert.equal(Card.isLead(beam()), false)
  assert.equal(Card.isLead({ display: { source: { verification: 'lead' } } }), true)
  assert.equal(Card.isLead({ render_mode: 'ghost' }), true)
})

test('elevations are written with a sign and three decimals', () => {
  assert.equal(Card.formatElevation(3.15), '+3.150')
  assert.equal(Card.formatElevation(-0.05), '−0.050')
  assert.equal(Card.formatElevation(0), '±0.000')
  assert.equal(Card.formatElevation(null), '')
  assert.equal(Card.formatElevation(undefined), '')
})

test('the jump back to the drawing carries the drawing and every handle', () => {
  assert.deepEqual(Card.sourceJump(beam(), ''), {
    type: 'cdm-shower3d-open-source', scene_object_id: 'cmp:beam:1', component_id: 'cmp:beam:1', drawing_id: 'S17',
    drawing_ids: ['S17'], handles: ['1A', '2B', '3C'], label: 'KL1(10)', family: 'beam',
  })
  const two = beam()
  two.display.source.drawing_ids = ['S17', 'S18']
  two.display.source.drawings = ['S-17 (S17)', 'S-18 (S18)']
  assert.equal(Card.sourceJump(two, 'S18').drawing_id, 'S18')
  assert.deepEqual(Card.sourceJump(two, '').drawing_ids, ['S17', 'S18'])
  assert.equal(Card.sourceJump({ scene_object_id: 'n' }, ''), null, 'no source drawing, no jump')
  const bare = Card.sourceJump({ scene_object_id: 'x1', solid_type: 'wall_leaf', evidence_refs: ['cad-entity:57C41:4B4AB'] }, '')
  assert.equal(bare.drawing_id, '57C41')
  assert.deepEqual(bare.handles, ['4B4AB'])
})

test('host findings are indexed by whichever id they name', () => {
  const known = { 'cmp:beam:1': 'cmp:beam:1', 'bo-9': 'cmp:beam:1', x1: 'x1' }
  const index = Card.indexFindings([
    { finding_id: 'F1', title: 't', component_ids: ['cmp:beam:1'] },
    { finding_id: 'F2', title: 'u', scene_object_ids: ['x1', 'gone'] },
    { finding_id: 'F3', title: 'v', building_object_ids: ['bo-9'] },
    'not an object', null,
  ], (id) => known[id] || '')
  assert.deepEqual(index.get('cmp:beam:1').map((item) => item.finding_id), ['F1', 'F3'])
  assert.deepEqual(index.get('x1').map((item) => item.finding_id), ['F2'])
  assert.equal(index.has('gone'), false)
  assert.equal(Card.indexFindings(null).size, 0)
})

test('a finding that cites drawing entities lands on the members read from them', () => {
  const column = {
    scene_object_id: 'col-1', solid_type: 'column',
    display: { source: { drawing_ids: ['57C41', '57F92'], handles: ['4B4AB', '4b6c4'] } },
  }
  const wall = { scene_object_id: 'wall-1', solid_type: 'wall_leaf', evidence_refs: ['cad-entity:57C41:AAAA'] }
  assert.deepEqual(Card.sourceKeys(column), [
    Card.sourceKey('57C41', '4B4AB'), Card.sourceKey('57C41', '4B6C4'),
    Card.sourceKey('57F92', '4B4AB'), Card.sourceKey('57F92', '4B6C4'),
  ])
  assert.deepEqual(Card.sourceKeys({ scene_object_id: 'n' }), [])
  const bySource = new Map()
  for (const object of [column, wall]) {
    for (const key of Card.sourceKeys(object)) bySource.set(key, (bySource.get(key) || []).concat(object.scene_object_id))
  }
  const findings = [
    { finding_id: 'F1', title: '柱截面与柱表不符', evidence: [{ drawing_id: '57C41', handles: ['4b4ab', '4B6C4', 'ZZZZ'] }] },
    { finding_id: 'F2', title: '墙厚未注', drawing_id: '57C41', handles: ['aaaa'] },
    { finding_id: 'F3', title: '同号不同图', evidence: [{ drawing_id: 'OTHER', handles: ['4B4AB'] }] },
    { finding_id: 'F4', title: '点名构件的不再按图元归并', scene_object_ids: ['wall-1'], evidence: [{ drawing_id: '57C41', handles: ['4B4AB'] }] },
    { finding_id: 'F5', title: '没有句柄', evidence: [{ drawing_id: '57C41', handles: [] }, 'junk', null] },
  ]
  const index = Card.indexFindings(findings, (id) => (id === 'wall-1' ? id : ''), (key) => bySource.get(key))
  assert.deepEqual(index.get('col-1').map((item) => item.finding_id), ['F1'], 'two cited handles of one member are one finding on it')
  assert.deepEqual(index.get('wall-1').map((item) => item.finding_id), ['F2', 'F4'])
  assert.equal(index.size, 2, 'the same handle on another drawing is another entity')
  assert.equal(Card.indexFindings(findings, null).size, 1, 'without a source index only named members are found')
  // The card carries the drawing the finding is on, for the jump to it.
  const shown = Card.findingsOf(column, index.get('col-1'))
  assert.equal(shown[0].drawing_id, '57C41')
  assert.deepEqual(Card.findingEvidence(findings[1]), [{ drawing_id: '57C41', handles: ['aaaa'] }])
  assert.deepEqual(Card.findingEvidence('text'), [])
})

test('search matches mark, family name and ids, case-insensitively', () => {
  const object = beam()
  assert.equal(Card.matchesSearch(object, 'kl1'), true)
  assert.equal(Card.matchesSearch(object, '梁'), true)
  assert.equal(Card.matchesSearch(object, 'BO-9'), true)
  assert.equal(Card.matchesSearch(object, 'type:beam'), true)
  assert.equal(Card.matchesSearch(object, 'KZ'), false)
  assert.equal(Card.matchesSearch(object, ''), true)
})

// ---- viewer 2.1: layer groups, indicative members, members made of parts ----

const footing = () => ({
  scene_object_id: 'cmp:footing:1', solid_type: 'footing', z_bottom_m: -3, z_top_m: -2, render_mode: 'solid',
  geometry: {
    kind: 'opening_assembly', length_unit: 'm',
    footing_slope: { note: '坡面按台阶近似' },
    representations: [
      { role: 'footing_plate', axis: { start: [0, 0], end: [5.7, 0] }, depth_m: 5.7, z_bottom_m: -3, z_top_m: -2.65 },
      { role: 'footing_slope_step', axis: { start: [1, 0], end: [4.7, 0] }, depth_m: 3.7, z_bottom_m: -2.65, z_top_m: -2.4 },
      { role: 'footing_slope_step', axis: { start: [2, 0], end: [3.7, 0] }, depth_m: 1.7, z_bottom_m: -2.4, z_top_m: -2 },
    ],
  },
  display: {
    label: 'DJP04 独立基础', mark: 'DJP04', family: 'footing', family_label: '独立基础', layer_group: '基础',
    section: { cup: null, form: 'sloped', h_mm: [350, 650], h_total_mm: 1000, plan_sizes_mm: [[5700, 5700]], top_sizes_mm: [[900, 700]] },
    material: { basis: 'general_notes_material_table', concrete: 'C35', drawing_id: '84944', handles: ['93EEC'], row_text: '基础', status: 'resolved' },
    params: { formal_number: 4 },
  },
})

test('the new families have a name, a colour of their own and a layer group', () => {
  const byId = Object.fromEntries(Card.FAMILIES.map((family) => [family.id, family]))
  const expected = { footing: ['独立基础', 'foundation'], sump: ['集水坑', 'foundation'], foundation_beam: ['基础梁', 'foundation'], raft: ['筏板', 'foundation'], stair: ['楼梯', 'stair'], post_pour_strip: ['后浇带', 'post_pour'] }
  for (const [id, [label, group]] of Object.entries(expected)) {
    assert.equal(byId[id].label, label)
    assert.equal(byId[id].group, group)
    assert.equal(Card.familyLabel({ solid_type: id }), label)
  }
  assert.equal(new Set(Card.FAMILIES.map((family) => family.color)).size, Card.FAMILIES.length, 'no two families share a colour')
  const groups = new Set(Card.GROUPS.map((group) => group.id))
  for (const family of Card.FAMILIES) {
    assert.ok(groups.has(family.group), `${family.id} sits in a known group`)
    assert.ok([0, 1, 2].includes(family.depth), `${family.id} has a depth rank`)
  }
  assert.deepEqual(Card.GROUPS.filter((group) => ['foundation', 'stair', 'post_pour'].includes(group.id)).map((group) => [group.label, group.layer]),
    [['基础', 'foundation'], ['楼梯', 'stairs'], ['后浇带', 'post_pour']])
  // a slab gives way to what lies in its plane; a sump and a pour strip show on top
  assert.ok(byId.slab.depth < byId.beam.depth && byId.raft.depth < byId.sump.depth && byId.slab.depth < byId.post_pour_strip.depth)
})

test('a member is grouped by display.layer_group, and by its family without one', () => {
  assert.equal(Card.groupOf({ solid_type: 'beam' }), 'structure')
  assert.equal(Card.groupOf({ solid_type: 'footing' }), 'foundation')
  assert.equal(Card.groupOf({ solid_type: 'stair' }), 'stair')
  assert.equal(Card.groupOf({ solid_type: 'post_pour_strip' }), 'post_pour')
  assert.equal(Card.groupOf({ solid_type: 'beam', display: { layer_group: '基础' } }), 'foundation')
  assert.equal(Card.groupOf({ solid_type: 'slab', display: { layer_group: '楼梯' } }), 'stair')
  assert.equal(Card.groupOf({ solid_type: 'slab', display: { layer_group: '后浇带' } }), 'post_pour')
  assert.equal(Card.groupOf({ solid_type: 'beam', display: { layer_group: '没听过的图层' } }), 'structure')
  assert.equal(Card.groupOf(null), 'other')
  assert.equal(Card.groupInfo('foundation').label, '基础')
  assert.equal(Card.groupInfo('nope').id, 'other')
})

test('an indicative member is read from display.indicative and leads its card', () => {
  const object = beam()
  assert.equal(Card.indicativeOf(object), null)
  object.display.indicative = {
    label: '板图写的是建筑找坡标高，按柱图图名示意，待确认', basis: 'level_alias_by_column_schedule_title',
    evidence: [{ drawing_id: 'S29', handles: ['364B2', '364B6'] }, { drawing_id: '', handles: ['X'] }, 'junk'],
  }
  const indicative = Card.indicativeOf(object)
  assert.equal(indicative.label, '板图写的是建筑找坡标高，按柱图图名示意，待确认')
  assert.equal(indicative.basis, 'level_alias_by_column_schedule_title')
  assert.deepEqual(indicative.evidence, [{ drawing_id: 'S29', handles: ['364B2', '364B6'] }])
  // shorthand forms the builder may write
  assert.deepEqual(Card.indicativeOf({ display: { indicative: true } }), { label: '', basis: '', evidence: [], value_m: null })
  assert.equal(Card.indicativeOf({ display: { indicative: { label: 'x', value_m: 28.25 } } }).value_m, 28.25)
  // an end drawn at an indicative value says so in its row
  const ended = beam()
  ended.display.vertical.top = { symbol: 'level:屋面', status: 'unresolved', value_m: null, drawn_to_m: 28.25, indicative: true, note: '示意：按柱图图名画到 +28.250' }
  assert.equal(Card.cardModel(ended, {}).fields.find((item) => item.key === 'top').value, 'level:屋面 = 未解，示意画到 +28.250 m')
  assert.equal(Card.indicativeOf({ display: { indicative: '按 100 厚示意' } }).label, '按 100 厚示意')
  assert.equal(Card.indicativeOf({ display: { indicative: false } }), null)
  assert.equal(Card.indicativeOf({ display: { indicative: null } }), null)
  assert.equal(Card.indicativeOf({}), null)

  const model = Card.cardModel(object, {})
  assert.equal(model.indicative.label, indicative.label)
  assert.equal(model.fields[0].key, 'indicative', 'the indicative note is the first thing on the card')
  assert.ok(field(model, 'indicative').value.startsWith(Card.INDICATIVE_TAG))
  assert.ok(field(model, 'indicative').value.includes('待确认'))
  assert.equal(field(Card.cardModel(beam(), {}), 'indicative').present, false)
  // being indicative does not change what the card counts as complete
  assert.equal(Card.cardCompleteness(model).ratio, Card.cardCompleteness(Card.cardModel(beam(), {})).ratio)
  assert.ok(Card.matchesSearch(object, '示意'))
  assert.equal(Card.matchesSearch(beam(), '示意'), false)

  assert.deepEqual(Card.evidenceJump(object, indicative.evidence[0]), {
    type: 'cdm-shower3d-open-source', scene_object_id: 'cmp:beam:1', component_id: 'cmp:beam:1',
    drawing_id: 'S29', drawing_ids: ['S29'], handles: ['364B2', '364B6'], label: 'KL1(10)', family: 'beam',
  })
  assert.equal(Card.evidenceJump(object, { handles: ['1'] }), null)
  assert.equal(Card.evidenceJump(object, undefined), null)
})

test('a member made of solid parts lists them, and the foundation families write their own section', () => {
  const object = footing()
  assert.deepEqual(Card.partsOf(object), [{ role: 'footing_plate', label: '底板', count: 1 }, { role: 'footing_slope_step', label: '坡面台阶', count: 2 }])
  assert.deepEqual(Card.partsOf(beam()), [])
  const model = Card.cardModel(object, {})
  assert.equal(model.group, 'foundation')
  assert.equal(field(model, 'layer_group').value, '基础')
  assert.equal(field(model, 'parts').value, '底板 1 + 坡面台阶 2')
  assert.equal(field(model, 'representation').value, '坡面按台阶近似')
  assert.equal(field(model, 'section').value, '5700×5700，坡形 h1/h2 350/650，总高 1000，顶面 900×700 mm')
  assert.equal(field(model, 'material').value, 'C35')
  assert.equal(field(model, 'material').note, '材料表「基础」一行')
  assert.ok(!/formal_number/.test(field(model, 'section').value))

  const sump = Card.cardModel({ solid_type: 'sump', z_bottom_m: -3.3, z_top_m: -2.5, display: { section: { a_mm: 800, b_mm: 800, depth_mm: 800 } } }, {})
  assert.equal(field(sump, 'section').value, '800×800，深 800 mm')
  const strip = Card.cardModel({ solid_type: 'post_pour_strip', z_bottom_m: 18.73, z_top_m: 18.85, display: { section: { thickness_mm: 120, width_mm: 800 }, material: { reason: 'per_general_notes_detail_not_read', status: 'unresolved' } } }, {})
  assert.equal(field(strip, 'section').value, '宽 800，厚 120 mm')
  assert.equal(field(strip, 'height').label, '厚度')
  assert.equal(field(strip, 'material').value, '未写明')
  assert.equal(field(strip, 'material').warn, true)
  assert.equal(field(strip, 'layer_group').present, false, 'a one-family group is not repeated as a layer')

  const flight = Card.cardModel({
    solid_type: 'stair', z_bottom_m: 11.5, z_top_m: 13.375,
    geometry: { kind: 'opening_assembly', stair_flight: { note: '斜板按踏步分段近似' }, representations: [{ role: 'stair_step' }, { role: 'stair_step' }, { role: 'stair_step' }] },
    display: { family: 'stair', section: { shapes: [{ riser_mm: 156.25, risers: 12, tread_mm: 270, treads: 11 }], width_mm: null }, params: { part: 'flight', stair: '楼梯3' } },
  }, {})
  assert.equal(field(flight, 'part').value, '楼梯3 · 梯段')
  assert.equal(field(flight, 'parts').value, '踏步 3')
  assert.equal(field(flight, 'representation').value, '斜板按踏步分段近似')
  assert.match(field(flight, 'section').value, /11×270/)
  assert.match(field(flight, 'section').value, /12×156\.25/)
  const landing = Card.cardModel({ solid_type: 'stair', z_bottom_m: 4.05, z_top_m: 4.15, display: { family: 'stair', section: null, params: { part: 'landing', stair: '楼梯3' } } }, {})
  assert.equal(field(landing, 'part').value, '楼梯3 · 平台')
  assert.equal(field(landing, 'section').value, '厚 100 mm（按几何）', 'no written section: the thickness the solid was drawn with')
})

test('material is written as a grade, not as a dump of the record', () => {
  assert.deepEqual(Card.materialOf('C30'), { value: 'C30', note: '', unresolved: false })
  assert.equal(Card.materialOf({ concrete: 'C35', impermeability: 'P6' }).value, 'C35 · 抗渗 P6')
  assert.equal(Card.materialOf({ reason: 'grade_not_stated_for_stairs', status: 'unresolved' }).note, '总说明未写楼梯的混凝土等级')
  assert.equal(Card.materialOf({ something: 'else', handles: ['1'] }).value, 'else')
  assert.equal(Card.materialOf(null).value, '')
})

// ---- viewer 2.2: the structural look ----

test('every family has a concrete colour: a light grey with a faint hue of its own', () => {
  const seen = new Set()
  for (const family of Card.FAMILIES) {
    assert.match(family.concrete, /^#[0-9a-f]{6}$/, family.id)
    const [r, g, b] = Card.hexToRgb(family.concrete)
    const high = Math.max(r, g, b)
    const low = Math.min(r, g, b)
    assert.ok(low >= 140 && high <= 225, `${family.id} is a light grey`)
    assert.ok((high - low) / high <= 0.22, `${family.id} keeps only a faint hue`)
    seen.add(family.concrete)
    // the category colour stays what it was: the other palette of the switch
    assert.notEqual(family.concrete, family.color)
  }
  assert.equal(seen.size, Card.FAMILIES.length, 'no two families share a concrete colour')
})

test('review finding severities normalize, rank, and pick distinct colours', () => {
  assert.equal(Card.normalizeSeverity('critical'), 'critical')
  assert.equal(Card.normalizeSeverity('P0'), 'critical')
  assert.equal(Card.normalizeSeverity('high'), 'high')
  assert.equal(Card.normalizeSeverity('major'), 'high')
  assert.equal(Card.normalizeSeverity('medium'), 'medium')
  assert.equal(Card.normalizeSeverity('low'), 'low')
  assert.equal(Card.normalizeSeverity('minor'), 'low')
  assert.equal(Card.normalizeSeverity(''), 'medium')
  assert.equal(Card.normalizeSeverity('unknown'), 'medium')

  const codes = Card.SEVERITIES.map((id) => Card.severityInfo(id).code)
  assert.deepEqual(codes, [3, 2, 1, 0])
  const colours = new Set(Card.SEVERITIES.map((id) => Card.severityInfo(id).color))
  assert.equal(colours.size, 4, 'every severity tier has its own colour')

  assert.equal(Card.highestSeverity([]), '')
  assert.equal(Card.highestSeverity([{ severity: 'low' }, { severity: 'medium' }]), 'medium')
  assert.equal(Card.highestSeverity([{ severity: 'medium' }, { severity: 'high' }, { severity: 'low' }]), 'high')
  assert.equal(Card.highestSeverity([{ severity: 'high' }, { severity: 'critical' }]), 'critical')
})
