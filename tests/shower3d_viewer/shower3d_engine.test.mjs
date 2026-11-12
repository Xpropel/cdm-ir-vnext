// Geometry, buffers, pick encoding, camera and culling of the 3D viewer's WebGL engine.
// Run: node --test tests/shower3d_viewer/
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(import.meta.url)
const Engine = require('../../cdm_ir/preview/assets/shower3d/shower3d-engine.js')

const column = (id, x, y, z0, z1, extra = {}) => ({
  scene_object_id: id, solid_type: 'column', z_bottom_m: z0, z_top_m: z1,
  geometry: { kind: 'point_profile_extrusion', origin: [x, y], profile: { shape: 'rectangle', width_m: 0.6, depth_m: 0.4 }, length_unit: 'm' },
  ...extra,
})
const slab = (id, points, z0, z1, extra = {}) => ({
  scene_object_id: id, solid_type: 'slab', z_bottom_m: z0, z_top_m: z1,
  geometry: { kind: 'slab_extrusion', points, length_unit: 'm' }, ...extra,
})
const beam = (id, start, end, z0, z1) => ({
  scene_object_id: id, solid_type: 'beam', z_bottom_m: z0, z_top_m: z1,
  geometry: { kind: 'beam_axis_extrusion', axis: { start, end }, thickness_m: 0.3, length_unit: 'm' },
})
const L_RING = [[0, 0], [4, 0], [4, 4], [2, 4], [2, 2], [0, 2]]
const records = (objects) => objects.map((object, index) => ({ object, context: false, index }))
const close = (a, b, eps = 1e-6) => Math.abs(a - b) <= eps

function triangleArea(ring, a, b, c) {
  const [p, q, r] = [ring[a], ring[b], ring[c]]
  return ((q[0] - p[0]) * (r[1] - p[1]) - (r[0] - p[0]) * (q[1] - p[1])) / 2
}

test('triangulate covers a concave outline exactly, counter-clockwise', () => {
  const ring = Engine.cleanRing(L_RING)
  const indices = Engine.triangulate(ring)
  assert.equal(indices.length, (ring.length - 2) * 3)
  let area = 0
  for (let at = 0; at < indices.length; at += 3) {
    const piece = triangleArea(ring, indices[at], indices[at + 1], indices[at + 2])
    assert.ok(piece > 0, 'every triangle keeps the outline orientation')
    area += piece
  }
  assert.ok(close(area, 12), `area ${area}`)
  assert.ok(close(Engine.signedArea(ring), 12))
})

test('cleanRing drops a repeated closing point and turns a clockwise outline around', () => {
  const closed = Engine.cleanRing([[0, 0], [2, 0], [2, 1], [0, 1], [0, 0]])
  assert.equal(closed.length, 4)
  const clockwise = Engine.cleanRing([[0, 0], [0, 1], [2, 1], [2, 0]])
  assert.ok(Engine.signedArea(clockwise) > 0)
  assert.equal(Engine.cleanRing([[0, 0], [1, 0]]), null, 'two points are not an outline')
  assert.equal(Engine.cleanRing([[0, 0], [1, 0], [2, 0]]), null, 'neither are three points on a line')
})

test('objectPrisms reads the three extrusion kinds and marks an assumed height', () => {
  const rect = Engine.objectPrisms(column('c', 1, 2, 0, 3))
  assert.equal(rect.assumed, false)
  assert.equal(rect.prisms.length, 1)
  assert.ok(close(rect.prisms[0].box.cx, 1) && close(rect.prisms[0].box.cy, 2))
  assert.ok(close(rect.prisms[0].box.hx, 0.3) && close(rect.prisms[0].box.hy, 0.2))
  assert.deepEqual([rect.prisms[0].z0, rect.prisms[0].z1], [0, 3])

  const along = Engine.objectPrisms(beam('b', [0, 0], [3, 4], 2.4, 3)).prisms[0]
  assert.ok(close(along.box.hx, 2.5) && close(along.box.hy, 0.15))
  assert.ok(close(along.box.cos, 0.6) && close(along.box.sin, 0.8))

  const plate = Engine.objectPrisms(slab('s', L_RING, 2.9, 3)).prisms[0]
  assert.equal(plate.box, null, 'a concave outline is not an instanced box')
  assert.equal(plate.ring.length, 6)

  const loose = Engine.objectPrisms(column('n', 1, 2, null, null))
  assert.equal(loose.assumed, true)
  assert.ok(loose.prisms[0].z1 - loose.prisms[0].z0 > 0)
  assert.equal(Engine.hasCompleteZ(column('n', 1, 2, null, 3)), false)
  assert.equal(Engine.hasCompleteZ(column('c', 1, 2, 0, 3)), true)
})

test('an unreadable geometry is carried as not drawable instead of throwing', () => {
  const broken = { scene_object_id: 'x', solid_type: 'beam', geometry: { kind: 'unresolved' }, z_bottom_m: 0, z_top_m: 1 }
  const built = Engine.buildBuffers(records([broken, column('c', 0, 0, 0, 3), { scene_object_id: 'y' }]))
  assert.equal(built.count, 3)
  assert.equal(built.objects[0].drawable, false)
  assert.equal(built.objects[1].drawable, true)
  assert.equal(built.objects[2].drawable, false)
  assert.equal(built.boxCount, 1)
})

test('buildBuffers instances boxes, merges polygons and tags every vertex with its object', () => {
  const built = Engine.buildBuffers(records([column('c', 1, 2, 0, 3), slab('s', L_RING, 2.9, 3), beam('b', [0, 0], [3, 4], 2.4, 3), column('n', 1, 2, null, null)]))
  assert.equal(built.count, 4)
  assert.equal(built.boxCount, 3)
  assert.equal(built.boxes.length, 3 * Engine.BOX_STRIDE)
  assert.equal(built.vertexCount, 12, 'top and bottom ring of the L slab')
  assert.equal(built.indexCount, 60, '4 + 4 cap triangles and 12 side triangles')
  assert.equal(built.edgeVertexCount, 36, '6 top, 6 bottom and 6 vertical edges')
  assert.equal(built.assumedCount, 1)
  assert.equal(built.triangleCount, 3 * 12 + 20)
  assert.deepEqual(built.bounds.min.map((v) => Math.round(v * 100) / 100), [-0.12, -0.09, 0])
  assert.deepEqual(built.bounds.max.map((v) => Math.round(v * 100) / 100), [4, 4.09, 3])

  const boxOwners = new Set()
  for (let at = 0; at < built.boxCount; at += 1) boxOwners.add(built.boxes[at * Engine.BOX_STRIDE + 8])
  assert.deepEqual([...boxOwners].sort(), [0, 2, 3])
  for (let at = 0; at < built.vertexCount; at += 1) assert.equal(built.vertices[at * Engine.VERTEX_STRIDE + 3], 1)
  for (let at = 0; at < built.edgeVertexCount; at += 1) assert.equal(built.edges[at * 4 + 3], 1)

  // positions are stored relative to the scene centre so that 32-bit floats keep millimetres
  const xs = []
  for (let at = 0; at < built.vertexCount; at += 1) xs.push(built.vertices[at * Engine.VERTEX_STRIDE] + built.origin[0])
  assert.ok(close(Math.min(...xs), 0, 1e-5) && close(Math.max(...xs), 4, 1e-5))
  for (const index of built.indices) assert.ok(index < built.vertexCount)
})

test('chunks keep each object in one piece and cover every buffer range once', () => {
  const objects = []
  for (let floor = 0; floor < 5; floor += 1) {
    for (let i = 0; i < 12; i += 1) {
      for (let j = 0; j < 8; j += 1) objects.push(column(`c-${floor}-${i}-${j}`, i * 8, j * 8, floor * 4, floor * 4 + 3.9))
    }
    objects.push(slab(`s-${floor}`, [[0, 0], [88, 0], [88, 56], [40, 56], [40, 30], [0, 30]], floor * 4 + 3.8, floor * 4 + 3.9))
  }
  const built = Engine.buildBuffers(records(objects))
  assert.ok(built.chunks.length > 8, `${built.chunks.length} chunks`)
  assert.equal(built.chunks.reduce((sum, chunk) => sum + chunk.boxCount, 0), built.boxCount)
  assert.equal(built.chunks.reduce((sum, chunk) => sum + chunk.indexCount, 0), built.indexCount)
  assert.equal(built.chunks.reduce((sum, chunk) => sum + chunk.edgeCount, 0), built.edgeVertexCount)
  assert.equal(built.chunks.reduce((sum, chunk) => sum + chunk.objects, 0), objects.length)
  let boxAt = 0
  for (const chunk of built.chunks) {
    assert.equal(chunk.boxStart, boxAt)
    boxAt += chunk.boxCount
    for (let axis = 0; axis < 3; axis += 1) assert.ok(chunk.min[axis] <= chunk.max[axis])
  }
})

test('pick colours round-trip and the empty colour is no object', () => {
  for (const index of [0, 1, 254, 255, 256, 65535, 65536, 70000, Engine.MAX_PICK_INDEX]) {
    const [r, g, b] = Engine.encodePickColor(index)
    assert.ok(r >= 0 && r <= 255 && g >= 0 && g <= 255 && b >= 0 && b <= 255)
    assert.equal(Engine.decodePickColor(r, g, b), index)
  }
  assert.equal(Engine.decodePickColor(0, 0, 0), -1)
  assert.notDeepEqual(Engine.encodePickColor(0), [0, 0, 0])
})

test('nearestPick takes the hit closest to the middle of the window', () => {
  const size = 5
  const pixels = new Uint8Array(size * size * 4)
  const put = (x, y, index) => pixels.set([...Engine.encodePickColor(index), 255], (y * size + x) * 4)
  assert.equal(Engine.nearestPick(pixels, size), -1)
  put(0, 0, 7)
  assert.equal(Engine.nearestPick(pixels, size), 7)
  put(3, 2, 9)
  assert.equal(Engine.nearestPick(pixels, size), 9)
  put(2, 2, 11)
  assert.equal(Engine.nearestPick(pixels, size), 11)
})

test('view presets look where their names say', () => {
  const at = (name, point) => {
    const preset = Engine.VIEW_PRESETS[name]
    return Engine.projectPoint({ azimuth: preset.azimuth, elevation: preset.elevation, target: [0, 0, 0], zoom: 10, pan: [0, 0] }, 800, 600, point)
  }
  // top: plan north is up, east is right, height does not move the point
  assert.ok(close(at('top', [1, 0, 0])[0] - at('top', [0, 0, 0])[0], 10, 1e-6))
  assert.ok(close(at('top', [0, 1, 0])[1] - at('top', [0, 0, 0])[1], -10, 1e-6))
  assert.ok(close(at('top', [0, 0, 5])[0], at('top', [0, 0, 0])[0], 1e-6) && close(at('top', [0, 0, 5])[1], at('top', [0, 0, 0])[1], 1e-6))
  // south elevation: east is right, up is up, depth along y does not move the point
  assert.ok(close(at('front', [1, 0, 0])[0] - at('front', [0, 0, 0])[0], 10, 1e-6))
  assert.ok(close(at('front', [0, 0, 1])[1] - at('front', [0, 0, 0])[1], -10, 1e-6))
  assert.ok(close(at('front', [0, 3, 0])[0], at('front', [0, 0, 0])[0], 1e-6))
  // north elevation mirrors it, east elevation shows north to the right
  assert.ok(close(at('back', [1, 0, 0])[0] - at('back', [0, 0, 0])[0], -10, 1e-6))
  assert.ok(close(at('east', [0, 1, 0])[0] - at('east', [0, 0, 0])[0], 10, 1e-6))
  assert.ok(close(at('west', [0, 1, 0])[0] - at('west', [0, 0, 0])[0], -10, 1e-6))
  for (const name of ['iso_sw', 'iso_se', 'iso_ne', 'iso_nw']) {
    assert.ok(close(Engine.VIEW_PRESETS[name].elevation, Engine.ISO_ELEVATION))
    assert.ok(at(name, [0, 0, 1])[1] < at(name, [0, 0, 0])[1], 'up stays up')
  }
  // the nearer of two points has the smaller depth in every preset
  const south = at('front', [0, -5, 0])
  const north = at('front', [0, 5, 0])
  assert.ok(south[2] !== north[2])
})

test('fitCamera puts the whole box inside the viewport and viewProjection agrees with projectPoint', () => {
  const bounds = { min: [-3, 10, -2], max: [85, 60, 31] }
  for (const name of Object.keys(Engine.VIEW_PRESETS)) {
    const preset = Engine.VIEW_PRESETS[name]
    const camera = Engine.fitCamera({ azimuth: preset.azimuth, elevation: preset.elevation, target: [0, 0, 0], zoom: 1, pan: [0, 0] }, bounds, 1200, 700)
    const corners = Engine.boundsCorners(bounds).map((corner) => Engine.projectPoint(camera, 1200, 700, corner))
    for (const [x, y] of corners) {
      assert.ok(x >= -0.5 && x <= 1200.5 && y >= -0.5 && y <= 700.5, `${name}: corner at ${x},${y}`)
    }
    const span = Math.max(...corners.map((p) => p[0])) - Math.min(...corners.map((p) => p[0]))
    const rise = Math.max(...corners.map((p) => p[1])) - Math.min(...corners.map((p) => p[1]))
    assert.ok(span > 1200 * 0.5 || rise > 700 * 0.5, `${name}: the model fills the view`)

    // the matrix the shader gets and the CPU projection put a point on the same pixel
    const origin = [41, 35, 14]
    const matrix = Engine.viewProjection(camera, 1200, 700, origin, 80)
    const point = [12.5, 48, 3.3]
    const rel = [point[0] - origin[0], point[1] - origin[1], point[2] - origin[2], 1]
    const clip = [0, 1, 2, 3].map((row) => matrix[row] * rel[0] + matrix[4 + row] * rel[1] + matrix[8 + row] * rel[2] + matrix[12 + row] * rel[3])
    const pixel = [(clip[0] / clip[3] + 1) / 2 * 1200, (1 - clip[1] / clip[3]) / 2 * 700]
    const cpu = Engine.projectPoint(camera, 1200, 700, point)
    assert.ok(close(pixel[0], cpu[0], 0.01) && close(pixel[1], cpu[1], 0.01), `${name}: ${pixel} vs ${cpu}`)
    assert.ok(clip[2] / clip[3] > -1 && clip[2] / clip[3] < 1, `${name}: inside the depth range`)
  }
})

test('chunks outside the view or outside the section box are not drawn', () => {
  const objects = []
  for (let i = 0; i < 20; i += 1) for (let j = 0; j < 20; j += 1) objects.push(column(`c-${i}-${j}`, i * 6, j * 6, 0, 3))
  const built = Engine.buildBuffers(records(objects))
  const top = Engine.VIEW_PRESETS.top
  const whole = Engine.fitCamera({ azimuth: top.azimuth, elevation: top.elevation, target: [0, 0, 0], zoom: 1, pan: [0, 0] }, built.bounds, 1000, 800)
  const all = Engine.visibleRanges(built.chunks, whole, 1000, 800, null)
  assert.equal(all.drawn, all.total)
  assert.equal(all.runs.reduce((sum, run) => sum + run.boxCount, 0), built.boxCount)

  const near = Engine.fitCamera(whole, { min: [0, 0, 0], max: [10, 10, 3] }, 1000, 800)
  const some = Engine.visibleRanges(built.chunks, near, 1000, 800, null)
  assert.ok(some.drawn > 0 && some.drawn < all.total / 4, `${some.drawn} of ${some.total} chunks`)
  const drawn = some.runs.reduce((sum, run) => sum + run.boxCount, 0)
  assert.ok(drawn >= 4 && drawn < built.boxCount / 4)

  const cut = Engine.visibleRanges(built.chunks, whole, 1000, 800, { min: [-1, -1, -1], max: [30, 200, 10] })
  assert.ok(cut.drawn > 0 && cut.drawn < all.total)
  assert.equal(Engine.boundsInView({ min: [500, 500, 0], max: [501, 501, 1] }, whole, 1000, 800, null), false)
  assert.equal(Engine.boundsInView({ min: [50, 50, 0], max: [51, 51, 1] }, whole, 1000, 800, null), true)
  assert.equal(Engine.boundsInView({ min: [50, 50, 0], max: [51, 51, 1] }, whole, 1000, 800, { min: [0, 0, 0], max: [10, 10, 10] }), false)
})

test('storeys come from storey_refs when the package has them, from elevation bands otherwise', () => {
  const tagged = records([
    column('a', 0, 0, 0, 4, { storey_refs: ['storey:F1'] }),
    column('b', 0, 0, 4, 8, { storey_refs: ['storey:F2'] }),
    column('c', 0, 0, 0, 8, { storey_refs: ['storey:F1', 'storey:F2'] }),
  ])
  const refs = Engine.deriveStoreys(tagged, ['storey:F1', 'storey:F2'])
  assert.equal(refs.kind, 'refs')
  assert.deepEqual(refs.storeys.map((storey) => storey.id), ['storey:F1', 'storey:F2'])
  assert.deepEqual(Engine.objectStoreys(tagged[2].object, refs), ['storey:F1', 'storey:F2'])

  const loose = []
  for (let floor = 0; floor < 3; floor += 1) {
    for (let i = 0; i < 6; i += 1) loose.push(slab(`s-${floor}-${i}`, [[i * 4, 0], [i * 4 + 4, 0], [i * 4 + 4, 4], [i * 4, 4]], floor * 4 + 3.88, floor * 4 + 4))
    for (let i = 0; i < 6; i += 1) loose.push(column(`c-${floor}-${i}`, i * 4, 0, floor * 4, floor * 4 + 4))
  }
  const bands = Engine.deriveStoreys(records(loose), [])
  assert.equal(bands.kind, 'bands')
  assert.equal(bands.storeys.length, 3)
  const first = Engine.objectStoreys(loose[0], bands)
  const last = Engine.objectStoreys(loose[loose.length - 1], bands)
  assert.equal(first.length, 1)
  assert.notEqual(first[0], last[0])
  // something standing above the top floor gets a band of its own
  const roofed = Engine.deriveStoreys(records(loose.concat([column('mast', 0, 0, 12, 15)])), [])
  assert.equal(roofed.storeys.length, 4)
  assert.equal(roofed.storeys[3].id, 'band:above')

  assert.equal(Engine.deriveStoreys(records([column('only', 0, 0, 0, 3)]), []).kind, 'none')
})

// ---- viewer 2.1: fitting beside the info card, the front face for the painter fallback ----

test('fitCamera keeps the model clear of a covered side of the viewport and centres it in the rest', () => {
  const bounds = { min: [-3, 10, -2], max: [85, 60, 31] }
  const inset = { right: 364 }
  for (const name of Object.keys(Engine.VIEW_PRESETS)) {
    const preset = Engine.VIEW_PRESETS[name]
    const start = { azimuth: preset.azimuth, elevation: preset.elevation, target: [0, 0, 0], zoom: 1, pan: [0, 0] }
    const plain = Engine.fitCamera(start, bounds, 1200, 700)
    const fitted = Engine.fitCamera(start, bounds, 1200, 700, null, inset)
    const corners = Engine.boundsCorners(bounds).map((corner) => Engine.projectPoint(fitted, 1200, 700, corner))
    const xs = corners.map((p) => p[0])
    const ys = corners.map((p) => p[1])
    assert.ok(Math.min(...xs) >= -0.5 && Math.max(...xs) <= 1200 - 364 + 0.5, `${name}: x ${Math.min(...xs)}..${Math.max(...xs)} stays left of the card`)
    assert.ok(Math.min(...ys) >= -0.5 && Math.max(...ys) <= 700.5, `${name}: inside top and bottom`)
    assert.ok(close((Math.min(...xs) + Math.max(...xs)) / 2, (1200 - 364) / 2, 0.5), `${name}: centred in the free width`)
    assert.ok(close((Math.min(...ys) + Math.max(...ys)) / 2, 350, 0.5), `${name}: centred in the height`)
    assert.ok(fitted.zoom <= plain.zoom + 1e-9, `${name}: never larger than without the card`)
    assert.deepEqual(plain.pan, [0, 0])
  }
  // no inset, an empty one and a nonsense one all mean the whole viewport
  const start = { azimuth: 0.3, elevation: 0.5, target: [0, 0, 0], zoom: 1, pan: [0, 0] }
  const whole = Engine.fitCamera(start, bounds, 1200, 700)
  assert.deepEqual(Engine.fitCamera(start, bounds, 1200, 700, null, null), whole)
  assert.deepEqual(Engine.fitCamera(start, bounds, 1200, 700, null, {}), whole)
  assert.deepEqual(Engine.fitCamera(start, bounds, 1200, 700, null, { right: -5, left: NaN }), whole)
  // all four sides
  const boxed = Engine.fitCamera(start, bounds, 1200, 700, 1, { left: 100, right: 300, top: 50, bottom: 150 })
  const points = Engine.boundsCorners(bounds).map((corner) => Engine.projectPoint(boxed, 1200, 700, corner))
  assert.ok(Math.min(...points.map((p) => p[0])) >= 99.5 && Math.max(...points.map((p) => p[0])) <= 900.5)
  assert.ok(Math.min(...points.map((p) => p[1])) >= 49.5 && Math.max(...points.map((p) => p[1])) <= 550.5)
})

test('frontFaceAt picks the face in front, and the member lying on a slab where their tops are level', () => {
  // screen faces [[x, y, depth]], depth growing towards the viewer
  const square = (x0, y0, x1, y1, depth) => [[x0, y0, depth], [x1, y0, depth], [x1, y1, depth], [x0, y1, depth]]
  const slab = { points: square(0, 0, 100, 100, 5), rank: 0 }
  const beam = { points: square(40, 0, 60, 100, 5), rank: 1 }
  const column = { points: square(45, 45, 55, 55, 9), rank: 1 }
  const below = { points: square(0, 0, 100, 100, 1), rank: 1 }

  // level tops: the beam, in whichever order the painter drew them
  assert.equal(Engine.frontFaceAt([slab, beam], 50, 20), 1)
  assert.equal(Engine.frontFaceAt([beam, slab], 50, 20), 0)
  // two pixels inside the slab, next to the beam: still the slab (no reach around an edge)
  assert.equal(Engine.frontFaceAt([slab, beam], 38, 20), 0)
  assert.equal(Engine.frontFaceAt([slab, beam], 62, 20), 0)
  // nearer beats rank and size
  assert.equal(Engine.frontFaceAt([below, slab, beam, column], 50, 50), 3)
  assert.equal(Engine.frontFaceAt([below, slab], 10, 10), 1)
  // equal rank in one plane: the smaller face
  const strip = { points: square(10, 10, 30, 90, 5), rank: 0 }
  assert.equal(Engine.frontFaceAt([slab, strip], 20, 50), 1)
  // nothing under the point, or nothing at all
  assert.equal(Engine.frontFaceAt([slab, beam], 150, 50), -1)
  assert.equal(Engine.frontFaceAt([], 1, 1), -1)
  // a face seen edge-on has no area to hit
  assert.equal(Engine.frontFaceAt([{ points: [[0, 0, 1], [10, 0, 2], [20, 0, 3]], rank: 5 }], 5, 0), -1)

  // a sloping face: its depth at the point decides, not its mean depth
  const ramp = { points: [[0, 0, 0], [100, 0, 20], [100, 100, 20], [0, 100, 0]], rank: 1 }
  const flat = { points: square(0, 0, 100, 100, 10), rank: 1 }
  assert.equal(Engine.frontFaceAt([ramp, flat], 20, 50), 1, 'left of the crossing the flat face is in front')
  assert.equal(Engine.frontFaceAt([ramp, flat], 80, 50), 0, 'right of it the ramp is')
  assert.ok(close(Engine.faceDepthAt(ramp.points, 25, 50), 5))
  assert.ok(close(Engine.faceArea(slab.points), 10000))
})

test('expandBoxes writes each instanced box out as eight corners in box order', () => {
  const stride = Engine.BOX_STRIDE
  const angle = Math.PI / 6
  // cx, cy, z0, hx, hy, h, cos, sin, object index
  const boxes = new Float32Array([
    10, 20, 3, 0.25, 0.3, 4.2, 1, 0, 0,
    -5, 8, -1.5, 2, 0.15, 0.6, Math.cos(angle), Math.sin(angle), 7
  ])
  const plain = Engine.expandBoxes(boxes, 2)
  const template = Engine.unitBox()
  assert.equal(plain.vertices.length, 2 * 8 * 4)
  assert.equal(plain.triangles.length, 2 * 36)
  assert.equal(plain.edges.length, 2 * 24)
  // the corner positions are the ones the instanced vertex shader computes
  for (let box = 0; box < 2; box += 1) {
    const at = box * stride
    for (let corner = 0; corner < 8; corner += 1) {
      const lx = template.positions[corner * 3] * boxes[at + 3]
      const ly = template.positions[corner * 3 + 1] * boxes[at + 4]
      const want = [
        boxes[at] + lx * boxes[at + 6] - ly * boxes[at + 7],
        boxes[at + 1] + lx * boxes[at + 7] + ly * boxes[at + 6],
        boxes[at + 2] + template.positions[corner * 3 + 2] * boxes[at + 5],
        boxes[at + 8]
      ]
      const got = Array.from(plain.vertices.subarray((box * 8 + corner) * 4, (box * 8 + corner) * 4 + 4))
      want.forEach((value, axis) => assert.ok(close(got[axis], value, 1e-4), `box ${box} corner ${corner} axis ${axis}`))
    }
  }
  // the second box: a 4 m long, 0.3 m wide, 0.6 m deep member turned 30 degrees
  const second = Array.from({ length: 8 }, (_, corner) => Array.from(plain.vertices.subarray((8 + corner) * 4, (8 + corner) * 4 + 3)))
  assert.ok(close(Math.hypot(second[1][0] - second[0][0], second[1][1] - second[0][1]), 4, 1e-4))
  assert.ok(close(Math.hypot(second[3][0] - second[0][0], second[3][1] - second[0][1]), 0.3, 1e-4))
  assert.ok(close(second[4][2] - second[0][2], 0.6, 1e-5))
  // indices: the unit box template shifted by eight per box, so a run of boxes is one index range
  assert.deepEqual(Array.from(plain.triangles.subarray(36, 72)), Array.from(template.triangles, (index) => index + 8))
  assert.deepEqual(Array.from(plain.edges.subarray(0, 24)), Array.from(template.edges))
  assert.ok(Array.from(plain.triangles.subarray(36)).every((index) => plain.vertices[index * 4 + 3] === 7))
  assert.equal(Engine.expandBoxes(new Float32Array(0), 0).vertices.length, 0)
})
