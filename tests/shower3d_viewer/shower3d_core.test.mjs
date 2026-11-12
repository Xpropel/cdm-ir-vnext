// Scene parsing and the shared helpers the viewer keeps from 1.x: scene validation, shard scopes,
// the Canvas 2D fallback mesh, and that the engine and the fallback read a scene the same way.
// Run: node --test tests/shower3d_viewer/*.test.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const ASSETS = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'cdm_ir', 'preview', 'assets', 'shower3d')
const Core = require(join(ASSETS, 'shower3d-core.js'))
const Engine = require(join(ASSETS, 'shower3d-engine.js'))

const scene = (objects, extra = {}) => ({
  schema_id: 'cdm.shower3d_scene/1.1.0', schema_version: '1.1.0', scene_id: 'scene:t', content_hash: 't',
  request: { scope: 'project' }, objects, context_objects: [], omissions: [], ...extra,
})
const column = (id) => ({
  scene_object_id: id, solid_type: 'column', z_bottom_m: 0, z_top_m: 3,
  geometry: { kind: 'point_profile_extrusion', origin: [1, 2], profile: { shape: 'rectangle', width_m: 0.6, depth_m: 0.4 }, length_unit: 'm' },
})

test('validateScene accepts both scene schema versions and names what is wrong otherwise', () => {
  assert.ok(Core.validateScene(scene([column('a'), column('b')])))
  assert.ok(Core.validateScene(scene([column('a')], { schema_id: 'cdm.shower3d_scene/1.0.0' })))
  assert.throws(() => Core.validateScene(scene([column('a')], { schema_id: 'cdm.shower3d_scene/9.0.0' })), /schema/)
  assert.throws(() => Core.validateScene(scene([column('a'), column('a')])), /重复/)
  assert.throws(() => Core.validateScene(scene([{ solid_type: 'column' }])), /scene_object_id/)
  assert.throws(() => Core.validateScene(scene([column('a')], { context_objects: undefined })), /对象数组/)
  assert.throws(() => Core.validateScene(scene([column('a')], { request: { scope: '' } })), /scope/)
  assert.throws(() => Core.validateScene(null), /schema/)
})

test('fields the viewer does not know are carried through untouched', () => {
  const object = Object.assign(column('a'), { display: { family: 'column', future_field: { nested: [1, 2] } }, another_new_key: 'x' })
  const checked = Core.validateScene(scene([object], { review_findings: [{ finding_id: 'F' }], something_new: true }))
  assert.equal(checked.objects[0].display.future_field.nested[1], 2)
  assert.equal(checked.objects[0].another_new_key, 'x')
  assert.equal(checked.something_new, true)
})

test('wide scopes and first-paint shards', () => {
  assert.equal(Core.canonicalizeScope('building'), 'project')
  assert.equal(Core.canonicalizeScope(' global '), 'project')
  assert.equal(Core.isWideScope('project'), true)
  assert.equal(Core.isWideScope('discipline:structure'), true)
  assert.equal(Core.isWideScope('storey:F1'), false)
  const index = { first_paint: { project: ['project'], 'discipline:structure': ['discipline:structure+storey:F1'] } }
  assert.deepEqual(Core.firstPaintScopes(index, 'building', ''), ['project'])
  assert.deepEqual(Core.firstPaintScopes(index, 'discipline:structure', ''), ['discipline:structure+storey:F1'])
  assert.deepEqual(Core.firstPaintScopes(index, 'project', 'storey:F2'), ['storey:F2'])
  assert.deepEqual(Core.firstPaintScopes({}, 'storey:F3', ''), ['storey:F3'])
})

test('the fallback painter and the WebGL engine read the same geometry', () => {
  const shapes = [
    column('c'),
    { scene_object_id: 's', solid_type: 'slab', z_bottom_m: 2.9, z_top_m: 3, geometry: { kind: 'slab_extrusion', points: [[0, 0], [4, 0], [4, 4], [2, 4], [2, 2], [0, 2]], length_unit: 'm' } },
    { scene_object_id: 'b', solid_type: 'beam', z_bottom_m: 2.4, z_top_m: 3, geometry: { kind: 'beam_axis_extrusion', axis: { start: [0, 0], end: [3, 4] }, thickness_m: 0.3, length_unit: 'm' } },
    // millimetre geometry and the older `shape` key
    { scene_object_id: 'mm', solid_type: 'wall_leaf', z_bottom_m: 0, z_top_m: 3, geometry: { shape: 'wall_axis_extrusion', axis: { start: [0, 0], end: [6000, 0] }, thickness: 200, length_unit: 'mm' } },
  ]
  for (const object of shapes) {
    const mesh = Core.meshObject(object)
    const prisms = Engine.objectPrisms(object).prisms
    assert.ok(mesh.points.length > 0, `${object.scene_object_id}: fallback mesh`)
    assert.ok(prisms.length > 0, `${object.scene_object_id}: engine prisms`)
    const box = (points) => [0, 1, 2].map((axis) => [Math.min(...points.map((p) => p[axis])), Math.max(...points.map((p) => p[axis]))])
    const fromMesh = box(mesh.points)
    const fromPrisms = box(prisms.flatMap((prism) => prism.ring.flatMap((point) => [[point[0], point[1], prism.z0], [point[0], point[1], prism.z1]])))
    for (let axis = 0; axis < 3; axis += 1) {
      assert.ok(Math.abs(fromMesh[axis][0] - fromPrisms[axis][0]) < 1e-6 && Math.abs(fromMesh[axis][1] - fromPrisms[axis][1]) < 1e-6,
        `${object.scene_object_id}: axis ${axis} ${fromMesh[axis]} vs ${fromPrisms[axis]}`)
    }
  }
  const metres = Engine.objectPrisms(shapes[3]).prisms[0]
  assert.ok(Math.abs(metres.box.hx - 3) < 1e-9 && Math.abs(metres.box.hy - 0.1) < 1e-9, 'millimetres are scaled to metres')
})

test('visual state follows status and render mode', () => {
  assert.equal(Core.visualState(column('a'), false), 'solid')
  assert.equal(Core.visualState(column('a'), true), 'context')
  assert.equal(Core.visualState(Object.assign(column('a'), { render_mode: 'ghost' }), false), 'context')
  assert.equal(Core.visualState(Object.assign(column('a'), { render_mode: 'void' }), false), 'void')
  assert.equal(Core.visualState(Object.assign(column('a'), { status: 'conflicted' }), false), 'conflicted')
  assert.equal(Core.visualState({ scene_object_id: 'u', solid_type: 'beam', geometry: { kind: 'unresolved' } }, false), 'omitted')
})

test('the three scripts agree on the viewer version and the page loads them in order', () => {
  const html = readFileSync(join(ASSETS, 'index.html'), 'utf8')
  const order = ['manifest.data.js', 'shower3d-core.js', 'shower3d-engine.js', 'shower3d-card.js', 'shower3d-gl.js', 'shower3d.js']
  let at = -1
  for (const name of order) {
    const found = html.indexOf(name, at + 1)
    assert.ok(found > at, `${name} is loaded after the previous script`)
    at = found
  }
  const app = readFileSync(join(ASSETS, 'shower3d.js'), 'utf8')
  const version = /const VIEWER_VERSION = "([^"]+)"/.exec(app)
  assert.ok(version, 'shower3d.js declares its version')
  assert.equal(Core.VERSION, version[1])
  // names an external QA hook patches or calls; renaming them breaks cadh_eval/harness/qa3d.py
  for (const needle of ['  async function boot() {', '  function distantHides(object) {\n', 'window.CDM_IR_3D_QA = {', 'window.CDM_IR_3D_RUNTIME']) {
    assert.ok(app.includes(needle), `shower3d.js keeps ${JSON.stringify(needle)}`)
  }
  // every element the script looks up by id exists in the page
  const ids = new Set([...html.matchAll(/\sid="([^"]+)"/g)].map((match) => match[1]))
  const wanted = [...app.matchAll(/document\.getElementById\("([^"]+)"\)/g)].map((match) => match[1])
  assert.ok(wanted.length > 30)
  const generated = /^(layer|storey)-/
  for (const id of wanted) assert.ok(ids.has(id) || generated.test(id), `index.html has #${id}`)
})
