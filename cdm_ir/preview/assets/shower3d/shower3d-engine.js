// 3D_Shower engine maths: everything the WebGL renderer needs that can run without a GL context.
// Scene objects become prisms (a plan ring extruded between two elevations); rectangles are drawn
// as instances of one unit box, every other ring is triangulated and merged into one buffer.
// Objects are grouped into spatial chunks so that the renderer can skip what the view cannot see.
(function (root, factory) {
  const core = root.CDMIR3D || (typeof require === "function" ? require("./shower3d-core.js") : null);
  const api = factory(core);
  if (typeof module === "object" && module.exports) module.exports = api;
  root.CDMIR3DEngine = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function (Core) {
  "use strict";

  const EPS = 1e-9;
  const ASSUMED_STOREY_HEIGHT_M = 3.0;
  const BOX_STRIDE = 9;      // cx, cy, z0, hx, hy, h, cos, sin, object index
  const VERTEX_STRIDE = 4;   // x, y, z, object index
  const STATE_TEXTURE_WIDTH = 1024;
  const CHUNK_CELLS = 4;
  const CHUNK_BAND_M = 4.0;
  const MAX_PICK_INDEX = 0xFFFFFE;
  const ISO_ELEVATION = Math.atan(1 / Math.sqrt(2));
  const MAX_ELEVATION = Math.PI / 2;

  // Camera azimuth/elevation of the fixed views. The viewer looks from the named side.
  const VIEW_PRESETS = {
    top: { label: "俯视", azimuth: -Math.PI / 2, elevation: MAX_ELEVATION },
    front: { label: "南立面", azimuth: -Math.PI / 2, elevation: 0 },
    back: { label: "北立面", azimuth: Math.PI / 2, elevation: 0 },
    east: { label: "东立面", azimuth: 0, elevation: 0 },
    west: { label: "西立面", azimuth: Math.PI, elevation: 0 },
    iso_sw: { label: "西南等轴测", azimuth: -3 * Math.PI / 4, elevation: ISO_ELEVATION },
    iso_se: { label: "东南等轴测", azimuth: -Math.PI / 4, elevation: ISO_ELEVATION },
    iso_ne: { label: "东北等轴测", azimuth: Math.PI / 4, elevation: ISO_ELEVATION },
    iso_nw: { label: "西北等轴测", azimuth: 3 * Math.PI / 4, elevation: ISO_ELEVATION }
  };

  function finite(value) {
    return typeof value === "number" && Number.isFinite(value);
  }

  // ---------------------------------------------------------------- plan rings

  function cross(a, b, c) {
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
  }

  function signedArea(ring) {
    let sum = 0;
    for (let index = 0; index < ring.length; index += 1) {
      const a = ring[index];
      const b = ring[(index + 1) % ring.length];
      sum += a[0] * b[1] - b[0] * a[1];
    }
    return sum / 2;
  }

  // A closed, counter-clockwise ring without repeated points; null when it has no area.
  function cleanRing(points) {
    if (!Array.isArray(points)) return null;
    const ring = [];
    points.forEach((point) => {
      if (!Array.isArray(point) || !finite(point[0]) || !finite(point[1])) return;
      const last = ring[ring.length - 1];
      if (last && Math.abs(last[0] - point[0]) < 1e-7 && Math.abs(last[1] - point[1]) < 1e-7) return;
      ring.push([point[0], point[1]]);
    });
    while (ring.length > 1) {
      const first = ring[0];
      const last = ring[ring.length - 1];
      if (Math.abs(first[0] - last[0]) < 1e-7 && Math.abs(first[1] - last[1]) < 1e-7) ring.pop();
      else break;
    }
    if (ring.length < 3) return null;
    const area = signedArea(ring);
    if (Math.abs(area) < 1e-10) return null;
    if (area < 0) ring.reverse();
    return ring;
  }

  function pointInTriangle(p, a, b, c) {
    return cross(a, b, p) > EPS && cross(b, c, p) > EPS && cross(c, a, p) > EPS;
  }

  // Ear clipping of a counter-clockwise ring. Returns vertex indices, three per triangle.
  function triangulate(ring) {
    const count = ring.length;
    if (count < 3) return [];
    if (count === 3) return [0, 1, 2];
    const left = [];
    for (let index = 0; index < count; index += 1) left.push(index);
    const out = [];
    let guard = count * count + 16;
    while (left.length > 3 && guard > 0) {
      guard -= 1;
      let clipped = false;
      for (let k = 0; k < left.length; k += 1) {
        const a = left[(k + left.length - 1) % left.length];
        const b = left[k];
        const c = left[(k + 1) % left.length];
        if (cross(ring[a], ring[b], ring[c]) <= 1e-12) continue;
        let blocked = false;
        for (let m = 0; m < left.length; m += 1) {
          const other = left[m];
          if (other === a || other === b || other === c) continue;
          if (pointInTriangle(ring[other], ring[a], ring[b], ring[c])) { blocked = true; break; }
        }
        if (blocked) continue;
        out.push(a, b, c);
        left.splice(k, 1);
        clipped = true;
        break;
      }
      if (clipped) continue;
      // No ear: drop the flattest corner (collinear run or a ring that crosses itself).
      let flattest = 0;
      let smallest = Infinity;
      for (let k = 0; k < left.length; k += 1) {
        const a = left[(k + left.length - 1) % left.length];
        const c = left[(k + 1) % left.length];
        const value = Math.abs(cross(ring[a], ring[left[k]], ring[c]));
        if (value < smallest) { smallest = value; flattest = k; }
      }
      if (smallest > 1e-9) {
        out.push(left[(flattest + left.length - 1) % left.length], left[flattest], left[(flattest + 1) % left.length]);
      }
      left.splice(flattest, 1);
    }
    if (left.length === 3 && Math.abs(cross(ring[left[0]], ring[left[1]], ring[left[2]])) > 1e-12) {
      out.push(left[0], left[1], left[2]);
    }
    return out;
  }

  // A four-corner ring that is a rectangle (any rotation): centre, half sizes and rotation.
  function ringBox(ring) {
    if (!ring || ring.length !== 4) return null;
    const [p0, p1, p2, p3] = ring;
    const e0 = [p1[0] - p0[0], p1[1] - p0[1]];
    const e1 = [p2[0] - p1[0], p2[1] - p1[1]];
    const l0 = Math.hypot(e0[0], e0[1]);
    const l1 = Math.hypot(e1[0], e1[1]);
    if (l0 < 1e-7 || l1 < 1e-7) return null;
    const tolerance = 1e-5 * Math.max(l0, l1, 1);
    if (Math.abs(p0[0] + p2[0] - p1[0] - p3[0]) > tolerance || Math.abs(p0[1] + p2[1] - p1[1] - p3[1]) > tolerance) return null;
    if (Math.abs(e0[0] * e1[0] + e0[1] * e1[1]) > 1e-6 * l0 * l1 + 1e-12) return null;
    return {
      cx: (p0[0] + p2[0]) / 2,
      cy: (p0[1] + p2[1]) / 2,
      hx: l0 / 2,
      hy: l1 / 2,
      cos: e0[0] / l0,
      sin: e0[1] / l0
    };
  }

  // ---------------------------------------------------------------- object → prisms

  function hasCompleteZ(object) {
    const geometry = (object && object.geometry) || {};
    const pair = (value) => {
      if (Array.isArray(value) && value.length >= 2) return finite(value[0]) && finite(value[1]) && value[1] > value[0];
      if (value && typeof value === "object") {
        const bottom = [value.bottom_m, value.bottom, value.z_bottom_m, value.z_bottom].find(finite);
        const top = [value.top_m, value.top, value.z_top_m, value.z_top].find(finite);
        return finite(bottom) && finite(top) && top > bottom;
      }
      return false;
    };
    return pair(object && object.display_clip)
      || pair(geometry.display_z_range_m)
      || pair(geometry.source_z_range_m)
      || (finite(geometry.z_bottom_m) && finite(geometry.z_top_m) && geometry.z_top_m > geometry.z_bottom_m)
      || (finite(object && object.z_bottom_m) && finite(object && object.z_top_m) && object.z_top_m > object.z_bottom_m);
  }

  function withAssumedHeight(object) {
    const geometry = object.geometry ? Object.assign({}, object.geometry) : {};
    geometry.source_z_range_m = [0, ASSUMED_STOREY_HEIGHT_M];
    return Object.assign({}, object, { geometry: geometry });
  }

  // Prisms of one scene object: [{ring, z0, z1, box}], plus whether the height had to be assumed.
  function objectPrisms(object) {
    let parts = Core.directGeometryParts(object).filter((part) => part.range && part.range.complete);
    let assumed = false;
    if (!parts.length && !hasCompleteZ(object)) {
      parts = Core.directGeometryParts(withAssumedHeight(object)).filter((part) => part.range && part.range.complete);
      assumed = parts.length > 0;
    }
    const prisms = [];
    parts.forEach((part) => {
      let ring = null;
      if (part.polygon && part.polygon.length >= 3) ring = cleanRing(part.polygon);
      else {
        const line = part.axis || part.polygon;
        if (line && line.length >= 2) ring = cleanRing(thinStrip(line[0], line[1], 0.02));
      }
      if (!ring) return;
      prisms.push({ ring: ring, z0: part.range.bottom, z1: part.range.top, box: ringBox(ring), role: part.role });
    });
    return { prisms: prisms, assumed: assumed };
  }

  function thinStrip(a, b, width) {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const length = Math.hypot(dx, dy);
    if (length < 1e-9) return null;
    const ox = -dy / length * width / 2;
    const oy = dx / length * width / 2;
    return [[a[0] + ox, a[1] + oy], [b[0] + ox, b[1] + oy], [b[0] - ox, b[1] - oy], [a[0] - ox, a[1] - oy]];
  }

  function prismBounds(prisms) {
    if (!prisms.length) return null;
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    prisms.forEach((prism) => {
      prism.ring.forEach((point) => {
        if (point[0] < min[0]) min[0] = point[0];
        if (point[1] < min[1]) min[1] = point[1];
        if (point[0] > max[0]) max[0] = point[0];
        if (point[1] > max[1]) max[1] = point[1];
      });
      if (prism.z0 < min[2]) min[2] = prism.z0;
      if (prism.z1 > max[2]) max[2] = prism.z1;
    });
    return { min: min, max: max };
  }

  function mergeBounds(list) {
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    let any = false;
    (list || []).forEach((item) => {
      if (!item) return;
      any = true;
      for (let axis = 0; axis < 3; axis += 1) {
        if (item.min[axis] < min[axis]) min[axis] = item.min[axis];
        if (item.max[axis] > max[axis]) max[axis] = item.max[axis];
      }
    });
    return any ? { min: min, max: max } : null;
  }

  // ---------------------------------------------------------------- buffers

  // Unit box used by every instanced rectangle: x, y in [-1, 1], z in [0, 1].
  function unitBox() {
    const corners = [
      [-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0],
      [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]
    ];
    const positions = new Float32Array(24);
    corners.forEach((corner, index) => positions.set(corner, index * 3));
    const triangles = new Uint16Array([
      0, 2, 1, 0, 3, 2,       // bottom (seen from below)
      4, 5, 6, 4, 6, 7,       // top
      0, 1, 5, 0, 5, 4,       // sides, counter-clockwise from outside
      1, 2, 6, 1, 6, 5,
      2, 3, 7, 2, 7, 6,
      3, 0, 4, 3, 4, 7
    ]);
    const edges = new Uint16Array([
      0, 1, 1, 2, 2, 3, 3, 0,
      4, 5, 5, 6, 6, 7, 7, 4,
      0, 4, 1, 5, 2, 6, 3, 7
    ]);
    return { positions: positions, triangles: triangles, edges: edges };
  }

  // The instanced boxes written out as ordinary geometry: eight corners per box (x, y, z, object
  // index), with triangle and edge indices in box order, so that boxes `start .. start + count`
  // are the index range `start * 36 .. (start + count) * 36` (24 per box for the edges). A
  // software GL draws an instanced call one instance at a time; this is the same picture in
  // one call.
  function expandBoxes(boxes, boxCount) {
    const template = unitBox();
    const vertices = new Float32Array(boxCount * 32);
    const triangles = new Uint32Array(boxCount * 36);
    const edges = new Uint32Array(boxCount * 24);
    for (let box = 0; box < boxCount; box += 1) {
      const at = box * BOX_STRIDE;
      const cos = boxes[at + 6];
      const sin = boxes[at + 7];
      for (let corner = 0; corner < 8; corner += 1) {
        const x = template.positions[corner * 3] * boxes[at + 3];
        const y = template.positions[corner * 3 + 1] * boxes[at + 4];
        const out = (box * 8 + corner) * 4;
        vertices[out] = boxes[at] + x * cos - y * sin;
        vertices[out + 1] = boxes[at + 1] + x * sin + y * cos;
        vertices[out + 2] = boxes[at + 2] + template.positions[corner * 3 + 2] * boxes[at + 5];
        vertices[out + 3] = boxes[at + 8];
      }
      for (let index = 0; index < 36; index += 1) triangles[box * 36 + index] = box * 8 + template.triangles[index];
      for (let index = 0; index < 24; index += 1) edges[box * 24 + index] = box * 8 + template.edges[index];
    }
    return { vertices: vertices, triangles: triangles, edges: edges };
  }

  // GPU-ready buffers for a list of records ({object, context}); the record position is the
  // object index used by the pick pass, the state texture and the colour texture.
  function buildBuffers(records, options) {
    const settings = options || {};
    const count = records.length;
    const objects = new Array(count);
    const prismSets = new Array(count);
    let assumedCount = 0;
    for (let index = 0; index < count; index += 1) {
      const set = objectPrisms(records[index].object);
      prismSets[index] = set.prisms;
      if (set.assumed) assumedCount += 1;
      objects[index] = { bounds: prismBounds(set.prisms), drawable: set.prisms.length > 0, assumed: set.assumed, chunk: -1 };
    }
    const sceneBounds = mergeBounds(objects.map((item) => item.bounds));
    const origin = sceneBounds
      ? [0, 1, 2].map((axis) => (sceneBounds.min[axis] + sceneBounds.max[axis]) / 2)
      : [0, 0, 0];

    // Chunk key: elevation band, then a coarse plan cell.
    const cells = settings.chunkCells || CHUNK_CELLS;
    const band = settings.chunkBand || CHUNK_BAND_M;
    const sizeX = sceneBounds ? Math.max(sceneBounds.max[0] - sceneBounds.min[0], 1e-6) : 1;
    const sizeY = sceneBounds ? Math.max(sceneBounds.max[1] - sceneBounds.min[1], 1e-6) : 1;
    const keys = new Int32Array(count).fill(-1);
    for (let index = 0; index < count; index += 1) {
      const bounds = objects[index].bounds;
      if (!bounds) continue;
      const cx = Math.min(cells - 1, Math.floor(((bounds.min[0] + bounds.max[0]) / 2 - sceneBounds.min[0]) / sizeX * cells));
      const cy = Math.min(cells - 1, Math.floor(((bounds.min[1] + bounds.max[1]) / 2 - sceneBounds.min[1]) / sizeY * cells));
      const cz = Math.min(63, Math.max(0, Math.floor(((bounds.min[2] + bounds.max[2]) / 2 - sceneBounds.min[2]) / band)));
      keys[index] = (cz * cells + cy) * cells + cx;
    }
    const order = [];
    for (let index = 0; index < count; index += 1) if (keys[index] >= 0) order.push(index);
    order.sort((a, b) => keys[a] - keys[b] || a - b);

    let boxCount = 0;
    let vertexCount = 0;
    let indexCount = 0;
    let edgeVertexCount = 0;
    const triangulated = new Array(count);
    order.forEach((index) => {
      const list = [];
      prismSets[index].forEach((prism) => {
        if (prism.box) { boxCount += 1; list.push(null); return; }
        const triangles = triangulate(prism.ring);
        list.push(triangles);
        const n = prism.ring.length;
        vertexCount += n * 2;
        indexCount += triangles.length * 2 + n * 6;
        edgeVertexCount += n * 4 + sharpCorners(prism.ring).length * 2;
      });
      triangulated[index] = list;
    });

    const boxes = new Float32Array(boxCount * BOX_STRIDE);
    const vertices = new Float32Array(vertexCount * VERTEX_STRIDE);
    const indices = new Uint32Array(indexCount);
    const edges = new Float32Array(edgeVertexCount * VERTEX_STRIDE);
    const chunks = [];
    let boxAt = 0;
    let vertexAt = 0;
    let indexAt = 0;
    let edgeAt = 0;
    let chunk = null;
    let triangleCount = 0;

    order.forEach((index) => {
      const key = keys[index];
      if (!chunk || chunk.key !== key) {
        chunk = {
          key: key, objects: 0,
          boxStart: boxAt, boxCount: 0,
          indexStart: indexAt, indexCount: 0,
          edgeStart: edgeAt, edgeCount: 0,
          min: [Infinity, Infinity, Infinity], max: [-Infinity, -Infinity, -Infinity]
        };
        chunks.push(chunk);
      }
      objects[index].chunk = chunks.length - 1;
      chunk.objects += 1;
      const bounds = objects[index].bounds;
      for (let axis = 0; axis < 3; axis += 1) {
        if (bounds.min[axis] < chunk.min[axis]) chunk.min[axis] = bounds.min[axis];
        if (bounds.max[axis] > chunk.max[axis]) chunk.max[axis] = bounds.max[axis];
      }
      prismSets[index].forEach((prism, prismIndex) => {
        if (prism.box) {
          const at = boxAt * BOX_STRIDE;
          boxes[at] = prism.box.cx - origin[0];
          boxes[at + 1] = prism.box.cy - origin[1];
          boxes[at + 2] = prism.z0 - origin[2];
          boxes[at + 3] = prism.box.hx;
          boxes[at + 4] = prism.box.hy;
          boxes[at + 5] = prism.z1 - prism.z0;
          boxes[at + 6] = prism.box.cos;
          boxes[at + 7] = prism.box.sin;
          boxes[at + 8] = index;
          boxAt += 1;
          chunk.boxCount += 1;
          triangleCount += 12;
          return;
        }
        const ring = prism.ring;
        const n = ring.length;
        const base = vertexAt;
        for (let k = 0; k < n; k += 1) {
          const low = (base + k) * VERTEX_STRIDE;
          const high = (base + n + k) * VERTEX_STRIDE;
          vertices[low] = vertices[high] = ring[k][0] - origin[0];
          vertices[low + 1] = vertices[high + 1] = ring[k][1] - origin[1];
          vertices[low + 2] = prism.z0 - origin[2];
          vertices[high + 2] = prism.z1 - origin[2];
          vertices[low + 3] = vertices[high + 3] = index;
        }
        vertexAt += n * 2;
        const triangles = triangulated[index][prismIndex];
        const startIndex = indexAt;
        for (let k = 0; k < triangles.length; k += 3) {
          // bottom cap faces down, top cap faces up
          indices[indexAt] = base + triangles[k + 2];
          indices[indexAt + 1] = base + triangles[k + 1];
          indices[indexAt + 2] = base + triangles[k];
          indices[indexAt + 3] = base + n + triangles[k];
          indices[indexAt + 4] = base + n + triangles[k + 1];
          indices[indexAt + 5] = base + n + triangles[k + 2];
          indexAt += 6;
        }
        for (let k = 0; k < n; k += 1) {
          const next = (k + 1) % n;
          indices[indexAt] = base + k;
          indices[indexAt + 1] = base + next;
          indices[indexAt + 2] = base + n + next;
          indices[indexAt + 3] = base + k;
          indices[indexAt + 4] = base + n + next;
          indices[indexAt + 5] = base + n + k;
          indexAt += 6;
        }
        chunk.indexCount += indexAt - startIndex;
        triangleCount += (indexAt - startIndex) / 3;
        const startEdge = edgeAt;
        const pushEdge = (ax, ay, az, bx, by, bz) => {
          const at = edgeAt * VERTEX_STRIDE;
          edges[at] = ax - origin[0]; edges[at + 1] = ay - origin[1]; edges[at + 2] = az - origin[2]; edges[at + 3] = index;
          edges[at + 4] = bx - origin[0]; edges[at + 5] = by - origin[1]; edges[at + 6] = bz - origin[2]; edges[at + 7] = index;
          edgeAt += 2;
        };
        for (let k = 0; k < n; k += 1) {
          const next = (k + 1) % n;
          pushEdge(ring[k][0], ring[k][1], prism.z0, ring[next][0], ring[next][1], prism.z0);
          pushEdge(ring[k][0], ring[k][1], prism.z1, ring[next][0], ring[next][1], prism.z1);
        }
        sharpCorners(ring).forEach((k) => pushEdge(ring[k][0], ring[k][1], prism.z0, ring[k][0], ring[k][1], prism.z1));
        chunk.edgeCount += edgeAt - startEdge;
      });
    });

    return {
      count: count,
      origin: origin,
      bounds: sceneBounds,
      objects: objects,
      boxes: boxes,
      boxCount: boxCount,
      vertices: vertices,
      vertexCount: vertexCount,
      indices: indices,
      indexCount: indexAt,
      edges: edges,
      edgeVertexCount: edgeAt,
      chunks: chunks,
      triangleCount: triangleCount,
      assumedCount: assumedCount,
      byteLength: boxes.byteLength + vertices.byteLength + indices.byteLength + edges.byteLength
    };
  }

  // Ring corners that turn by more than ~12 degrees: the ones worth a vertical edge line.
  function sharpCorners(ring) {
    const out = [];
    const n = ring.length;
    for (let k = 0; k < n; k += 1) {
      const a = ring[(k + n - 1) % n];
      const b = ring[k];
      const c = ring[(k + 1) % n];
      const ux = b[0] - a[0];
      const uy = b[1] - a[1];
      const vx = c[0] - b[0];
      const vy = c[1] - b[1];
      const lu = Math.hypot(ux, uy);
      const lv = Math.hypot(vx, vy);
      if (lu < 1e-9 || lv < 1e-9) continue;
      const sine = Math.abs(ux * vy - uy * vx) / (lu * lv);
      if (sine > 0.2) out.push(k);
    }
    return out;
  }

  // ---------------------------------------------------------------- pick ids

  // Object index ↔ the colour written by the pick pass. Colour 0,0,0 is "nothing".
  function encodePickColor(index) {
    if (!Number.isInteger(index) || index < 0 || index > MAX_PICK_INDEX) return [0, 0, 0];
    const id = index + 1;
    return [id & 255, (id >> 8) & 255, (id >> 16) & 255];
  }

  function decodePickColor(r, g, b) {
    const id = (r & 255) | ((g & 255) << 8) | ((b & 255) << 16);
    return id - 1;
  }

  // The object nearest to the centre of a square block of pick pixels (RGBA rows), or -1.
  function nearestPick(pixels, size) {
    const centre = (size - 1) / 2;
    let best = -1;
    let bestDistance = Infinity;
    for (let y = 0; y < size; y += 1) {
      for (let x = 0; x < size; x += 1) {
        const at = (y * size + x) * 4;
        const index = decodePickColor(pixels[at], pixels[at + 1], pixels[at + 2]);
        if (index < 0) continue;
        const distance = (x - centre) * (x - centre) + (y - centre) * (y - centre);
        if (distance < bestDistance) { bestDistance = distance; best = index; }
      }
    }
    return best;
  }

  // ---------------------------------------------------------------- camera

  function cameraBasis(camera) {
    const az = camera.azimuth;
    const el = camera.elevation;
    return {
      right: [-Math.sin(az), Math.cos(az), 0],
      up: [-Math.sin(el) * Math.cos(az), -Math.sin(el) * Math.sin(az), Math.cos(el)],
      depth: [Math.cos(el) * Math.cos(az), Math.cos(el) * Math.sin(az), Math.sin(el)]
    };
  }

  function dot(a, b) {
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  }

  // World point → [screen x, screen y, depth towards the viewer] in CSS pixels.
  function projectPoint(camera, width, height, point) {
    const axes = cameraBasis(camera);
    const delta = [point[0] - camera.target[0], point[1] - camera.target[1], point[2] - camera.target[2]];
    return [
      width / 2 + camera.pan[0] + dot(delta, axes.right) * camera.zoom,
      height / 2 + camera.pan[1] - dot(delta, axes.up) * camera.zoom,
      dot(delta, axes.depth)
    ];
  }

  // Column-major 4×4 that maps (world − origin) to clip space for the orthographic camera.
  function viewProjection(camera, width, height, origin, radius) {
    const axes = cameraBasis(camera);
    const sx = 2 * camera.zoom / width;
    const sy = 2 * camera.zoom / height;
    const sz = -1 / Math.max(radius, 1e-6);
    const shift = [origin[0] - camera.target[0], origin[1] - camera.target[1], origin[2] - camera.target[2]];
    const m = new Float32Array(16);
    m[0] = axes.right[0] * sx; m[4] = axes.right[1] * sx; m[8] = axes.right[2] * sx;
    m[1] = axes.up[0] * sy; m[5] = axes.up[1] * sy; m[9] = axes.up[2] * sy;
    m[2] = axes.depth[0] * sz; m[6] = axes.depth[1] * sz; m[10] = axes.depth[2] * sz;
    m[12] = dot(shift, axes.right) * sx + 2 * camera.pan[0] / width;
    m[13] = dot(shift, axes.up) * sy - 2 * camera.pan[1] / height;
    m[14] = dot(shift, axes.depth) * sz;
    m[15] = 1;
    return m;
  }

  function boundsCorners(bounds) {
    const out = [];
    for (let i = 0; i < 8; i += 1) {
      out.push([
        i & 1 ? bounds.max[0] : bounds.min[0],
        i & 2 ? bounds.max[1] : bounds.min[1],
        i & 4 ? bounds.max[2] : bounds.min[2]
      ]);
    }
    return out;
  }

  // Zoom and target that put the bounds inside the viewport, keeping the camera angles.
  // `inset` ({left, right, top, bottom} in CSS pixels) is the part of the viewport something
  // else covers (the open info card): the bounds are fitted to, and centred in, what is left.
  function fitCamera(camera, bounds, width, height, fill, inset) {
    if (!bounds) return Object.assign({}, camera, { target: [0, 0, 0], zoom: 40, pan: [0, 0] });
    const edge = (name) => (inset && finite(inset[name]) && inset[name] > 0 ? inset[name] : 0);
    const left = edge("left");
    const right = edge("right");
    const top = edge("top");
    const bottom = edge("bottom");
    const freeWidth = Math.max(width - left - right, 1);
    const freeHeight = Math.max(height - top - bottom, 1);
    const target = [0, 1, 2].map((axis) => (bounds.min[axis] + bounds.max[axis]) / 2);
    const probe = { azimuth: camera.azimuth, elevation: camera.elevation, target: target, zoom: 1, pan: [0, 0] };
    let minX = Infinity; let maxX = -Infinity; let minY = Infinity; let maxY = -Infinity;
    boundsCorners(bounds).forEach((corner) => {
      const p = projectPoint(probe, 0, 0, corner);
      if (p[0] < minX) minX = p[0];
      if (p[0] > maxX) maxX = p[0];
      if (p[1] < minY) minY = p[1];
      if (p[1] > maxY) maxY = p[1];
    });
    const zoom = (fill == null ? 0.78 : fill) * Math.min(freeWidth / Math.max(maxX - minX, 0.01), freeHeight / Math.max(maxY - minY, 0.01));
    // The box centre projects to the middle of the projected box: shift it to the middle of
    // the free area.
    return { azimuth: camera.azimuth, elevation: camera.elevation, target: target, zoom: zoom, pan: [(left - right) / 2, (top - bottom) / 2] };
  }

  // ---------------------------------------------------------------- painter picking

  // Depth towards the viewer of a projected flat face ([[x, y, depth], ...]) at a screen point:
  // the plane through three of its corners that span an area. null for a face seen edge-on.
  function faceDepthAt(points, x, y) {
    const a = points[0];
    for (let i = 1; i + 1 < points.length; i += 1) {
      const b = points[i];
      const c = points[i + 1];
      const det = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1]);
      if (Math.abs(det) < 1e-9) continue;
      const u = ((x - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (y - a[1])) / det;
      const v = ((b[0] - a[0]) * (y - a[1]) - (x - a[0]) * (b[1] - a[1])) / det;
      return a[2] + u * (b[2] - a[2]) + v * (c[2] - a[2]);
    }
    return null;
  }

  function pointInFace(points, x, y) {
    let inside = false;
    for (let i = 0, j = points.length - 1; i < points.length; j = i, i += 1) {
      const a = points[i];
      const b = points[j];
      if ((a[1] > y) !== (b[1] > y) && x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]) inside = !inside;
    }
    return inside;
  }

  function faceArea(points) {
    let sum = 0;
    for (let i = 0; i < points.length; i += 1) {
      const a = points[i];
      const b = points[(i + 1) % points.length];
      sum += a[0] * b[1] - b[0] * a[1];
    }
    return Math.abs(sum) / 2;
  }

  // The face in front at a screen point, for the painter fallback that has no depth buffer:
  // faces are [{points: [[x, y, depth], ...], rank}], depth growing towards the viewer. Of the
  // faces under the point the nearest one wins; faces within `tolerance` of the nearest lie in
  // one plane (a beam flush with its slab), and there the higher rank, then the smaller face,
  // wins, so that the beam is not lost under the slab. Returns the index, or -1.
  function frontFaceAt(faces, x, y, tolerance) {
    const slack = tolerance == null ? 2e-3 : tolerance;
    const hits = [];
    let nearest = -Infinity;
    for (let index = 0; index < faces.length; index += 1) {
      const points = faces[index].points;
      if (!points || points.length < 3 || !pointInFace(points, x, y)) continue;
      const depth = faceDepthAt(points, x, y);
      if (depth == null) continue;
      hits.push({ index: index, depth: depth });
      if (depth > nearest) nearest = depth;
    }
    let best = -1;
    let bestRank = -Infinity;
    let bestArea = Infinity;
    hits.forEach((hit) => {
      if (hit.depth < nearest - slack) return;
      const face = faces[hit.index];
      const rank = finite(face.rank) ? face.rank : 0;
      const area = finite(face.area) ? face.area : faceArea(face.points);
      if (rank > bestRank || (rank === bestRank && area < bestArea)) {
        best = hit.index;
        bestRank = rank;
        bestArea = area;
      }
    });
    return best;
  }

  // Is any part of the box inside the viewport (and inside the section box, when one is set)?
  function boundsInView(bounds, camera, width, height, clip) {
    if (clip) {
      for (let axis = 0; axis < 3; axis += 1) {
        if (bounds.max[axis] < clip.min[axis] || bounds.min[axis] > clip.max[axis]) return false;
      }
    }
    let minX = Infinity; let maxX = -Infinity; let minY = Infinity; let maxY = -Infinity;
    const corners = boundsCorners(bounds);
    for (let index = 0; index < 8; index += 1) {
      const p = projectPoint(camera, width, height, corners[index]);
      if (p[0] < minX) minX = p[0];
      if (p[0] > maxX) maxX = p[0];
      if (p[1] < minY) minY = p[1];
      if (p[1] > maxY) maxY = p[1];
    }
    return maxX >= 0 && minX <= width && maxY >= 0 && minY <= height;
  }

  // Runs of buffer ranges for the chunks the camera can see; neighbours are joined into one draw.
  function visibleRanges(chunks, camera, width, height, clip) {
    const runs = [];
    let run = null;
    let drawn = 0;
    for (let index = 0; index < chunks.length; index += 1) {
      const chunk = chunks[index];
      if (!boundsInView(chunk, camera, width, height, clip)) { run = null; continue; }
      drawn += 1;
      if (run) {
        run.boxCount += chunk.boxCount;
        run.indexCount += chunk.indexCount;
        run.edgeCount += chunk.edgeCount;
      } else {
        run = {
          boxStart: chunk.boxStart, boxCount: chunk.boxCount,
          indexStart: chunk.indexStart, indexCount: chunk.indexCount,
          edgeStart: chunk.edgeStart, edgeCount: chunk.edgeCount
        };
        runs.push(run);
      }
    }
    return { runs: runs, drawn: drawn, total: chunks.length };
  }

  // ---------------------------------------------------------------- storeys

  // Storeys offered by the filter. Scene storey refs win; a scene without them is cut into bands
  // at the elevations where slab tops gather.
  function deriveStoreys(records, manifestStoreys) {
    const refs = [];
    const seen = new Set();
    (manifestStoreys || []).forEach((ref) => { if (ref && !seen.has(ref)) { seen.add(ref); refs.push(String(ref)); } });
    let anyRef = false;
    records.forEach((record) => {
      ((record.object && record.object.storey_refs) || []).forEach((ref) => {
        anyRef = true;
        if (!seen.has(ref)) { seen.add(ref); refs.push(String(ref)); }
      });
    });
    if (anyRef) {
      return { kind: "refs", storeys: refs.map((ref) => ({ id: ref, label: ref.replace(/^storey:/, "") })) };
    }
    const tops = new Map();
    const count = (value) => {
      const key = Math.round(value * 100) / 100;
      tops.set(key, (tops.get(key) || 0) + 1);
    };
    let slabs = 0;
    records.forEach((record) => {
      const object = record.object || {};
      const flat = object.solid_type === "slab" || (object.display && object.display.family === "slab");
      if (flat && finite(object.z_top_m)) { slabs += 1; count(object.z_top_m); }
    });
    if (!slabs) records.forEach((record) => { if (finite(record.object && record.object.z_top_m)) count(record.object.z_top_m); });
    const threshold = Math.max(2, Math.ceil(records.length / 400));
    const levels = [...tops.entries()].filter((entry) => entry[1] >= threshold).map((entry) => entry[0]).sort((a, b) => a - b);
    const merged = [];
    levels.forEach((level) => {
      if (!merged.length || level - merged[merged.length - 1] > 0.6) merged.push(level);
      else if ((tops.get(level) || 0) > (tops.get(merged[merged.length - 1]) || 0)) merged[merged.length - 1] = level;
    });
    if (merged.length < 2) return { kind: "none", storeys: [] };
    const storeys = [];
    for (let index = 0; index < merged.length; index += 1) {
      const low = index === 0 ? -Infinity : merged[index - 1];
      const high = merged[index];
      storeys.push({
        id: "band:" + high.toFixed(2),
        label: "标高 " + (high >= 0 ? "+" : "") + high.toFixed(3),
        low: low,
        high: high
      });
    }
    const roof = merged[merged.length - 1];
    if (records.some((record) => finite(record.object && record.object.z_top_m) && record.object.z_top_m > roof + 0.06)) {
      storeys.push({ id: "band:above", label: "标高 " + roof.toFixed(3) + " 以上", low: roof, high: Infinity });
    }
    return { kind: "bands", storeys: storeys };
  }

  // Storey ids one object belongs to, under the result of deriveStoreys.
  function objectStoreys(object, derived) {
    if (!derived || derived.kind === "none") return [];
    if (derived.kind === "refs") return ((object && object.storey_refs) || []).map(String);
    const top = object && object.z_top_m;
    if (!finite(top)) return [];
    for (let index = 0; index < derived.storeys.length; index += 1) {
      const storey = derived.storeys[index];
      if (top > storey.low + 0.06 && top <= storey.high + 0.06) return [storey.id];
    }
    return [];
  }

  return Object.freeze({
    ASSUMED_STOREY_HEIGHT_M,
    BOX_STRIDE,
    expandBoxes,
    ISO_ELEVATION,
    MAX_ELEVATION,
    MAX_PICK_INDEX,
    STATE_TEXTURE_WIDTH,
    VERTEX_STRIDE,
    VIEW_PRESETS,
    boundsCorners,
    boundsInView,
    buildBuffers,
    cameraBasis,
    cleanRing,
    decodePickColor,
    deriveStoreys,
    encodePickColor,
    faceArea,
    faceDepthAt,
    fitCamera,
    frontFaceAt,
    hasCompleteZ,
    mergeBounds,
    nearestPick,
    objectPrisms,
    objectStoreys,
    projectPoint,
    ringBox,
    signedArea,
    triangulate,
    unitBox,
    viewProjection,
    visibleRanges
  });
});
