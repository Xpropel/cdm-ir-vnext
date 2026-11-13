(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  root.CDMIR3D = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const VERSION = "2.2.0";
  const EPS = 1e-9;
  const LAYER_BY_SOLID_TYPE = {
    wall_leaf: "walls",
    door_void: "openings",
    window_void: "openings",
    opening_void: "openings",
    beam: "beams",
    column: "columns",
    slab: "slabs",
    raft: "foundation",
    footing: "foundation",
    sump: "foundation",
    foundation_beam: "foundation",
    stair: "stairs",
    post_pour_strip: "post_pour"
  };
  // Parts of an `opening_assembly` that are solid pieces of a member (the steps of a stair
  // flight, the plate and the slope steps of a pad footing), not openings cut into a host.
  const SOLID_PART_ROLES = { stair_step: true, footing_plate: true, footing_slope_step: true };
  const DISCIPLINE_SCOPE_IDS = "architecture|structure|electrical|hvac|plumbing";
  const SCENE_SCOPE_RE = new RegExp(
    "^(project|building|discipline:(" + DISCIPLINE_SCOPE_IDS + ")|storey:(?!\\.+$)[A-Za-z0-9._-]+|discipline:(" + DISCIPLINE_SCOPE_IDS + ")\\+storey:(?!\\.+$)[A-Za-z0-9._-]+)$"
  );
  const LOD_OBJECT_LIMIT = 800;
  const LOD_FACE_LIMIT = 20000;
  const DISTANT_ZOOM = 8;
  const EXPLODE_GAP_M = 4;
  const OBJECT_SCOPE_RE = /^object:(solid_id|candidate_group_id|building_object_id):(?![.]{2})(?!.*[\\/]).+$/;
  const LEGACY_SCOPES = { global: true, objects: true };
  const SCENE_SCHEMA_IDS = {
    "cdm.shower3d_scene/1.0.0": true,
    "cdm.shower3d_scene/1.1.0": true
  };

  function finite(value) {
    return typeof value === "number" && Number.isFinite(value);
  }

  function unitScale(unit) {
    const token = String(unit || "").trim().toLowerCase();
    if (["m", "meter", "metre", "meters", "metres"].includes(token)) return 1;
    if (["mm", "millimeter", "millimetre", "millimeters", "millimetres"].includes(token)) return 0.001;
    if (["cm", "centimeter", "centimetre", "centimeters", "centimetres"].includes(token)) return 0.01;
    return null;
  }

  function point2(value, scale) {
    if (!Array.isArray(value) || value.length < 2 || !finite(value[0]) || !finite(value[1])) return null;
    return [value[0] * scale, value[1] * scale];
  }

  function axisPolygon(axis, thickness, scale) {
    if (!axis || !finite(thickness) || thickness <= 0) return null;
    const start = point2(axis.start, scale);
    const end = point2(axis.end, scale);
    if (!start || !end) return null;
    const dx = end[0] - start[0];
    const dy = end[1] - start[1];
    const length = Math.hypot(dx, dy);
    if (length <= EPS) return null;
    const ox = -dy / length * thickness * scale / 2;
    const oy = dx / length * thickness * scale / 2;
    return [
      [start[0] + ox, start[1] + oy],
      [end[0] + ox, end[1] + oy],
      [end[0] - ox, end[1] - oy],
      [start[0] - ox, start[1] - oy]
    ];
  }

  function rectangleAt(origin, width, depth, scale, rotation) {
    const center = point2(origin, scale);
    if (!center || !finite(width) || !finite(depth) || width <= 0 || depth <= 0) return null;
    const hx = width * scale / 2;
    const hy = depth * scale / 2;
    const polygon = [
      [center[0] - hx, center[1] - hy], [center[0] + hx, center[1] - hy],
      [center[0] + hx, center[1] + hy], [center[0] - hx, center[1] + hy]
    ];
    return rotatePolygon(polygon, center, finite(rotation) ? rotation : 0);
  }

  function rotatePolygon(polygon, center, rotation) {
    if (!rotation) return polygon;
    const cosine = Math.cos(rotation);
    const sine = Math.sin(rotation);
    return polygon.map((point) => {
      const dx = point[0] - center[0];
      const dy = point[1] - center[1];
      return [
        center[0] + dx * cosine - dy * sine,
        center[1] + dx * sine + dy * cosine
      ];
    });
  }

  function circleAt(origin, radius, scale) {
    const center = point2(origin, scale);
    if (!center || !finite(radius) || radius <= 0) return null;
    const points = [];
    for (let index = 0; index < 28; index += 1) {
      const angle = index / 28 * Math.PI * 2;
      points.push([center[0] + Math.cos(angle) * radius * scale, center[1] + Math.sin(angle) * radius * scale]);
    }
    return points;
  }

  function polygonFromPoints(points, scale) {
    if (!Array.isArray(points)) return null;
    const result = points.map((item) => point2(item, scale)).filter(Boolean);
    return result.length >= 2 ? result : null;
  }

  function zRange(object, geometry) {
    const display = explicitRange(object && object.display_clip) || explicitRange(geometry && geometry.display_z_range_m);
    const source = explicitRange(geometry && geometry.source_z_range_m);
    const bottom = display ? display[0] : (source ? source[0] : (finite(geometry && geometry.z_bottom_m) ? geometry.z_bottom_m : object.z_bottom_m));
    const top = display ? display[1] : (source ? source[1] : (finite(geometry && geometry.z_top_m) ? geometry.z_top_m : object.z_top_m));
    return {
      bottom: finite(bottom) ? bottom : null,
      top: finite(top) ? top : null,
      complete: finite(bottom) && finite(top) && top > bottom
    };
  }

  function explicitRange(value) {
    if (Array.isArray(value) && value.length >= 2 && finite(value[0]) && finite(value[1])) return [value[0], value[1]];
    if (value && typeof value === "object") {
      const bottom = firstFinite(value.bottom_m, value.bottom, value.z_bottom_m, value.z_bottom);
      const top = firstFinite(value.top_m, value.top, value.z_top_m, value.z_top);
      if (finite(bottom) && finite(top)) return [bottom, top];
    }
    return null;
  }

  function directGeometryParts(object) {
    const geometry = object.geometry || {};
    const scale = unitScale(geometry.length_unit);
    if (scale === null || geometry.kind === "unresolved") return [];
    const parts = [];
    const range = zRange(object, geometry);
    const kind = geometry.kind || geometry.shape;

    if (["wall_axis_extrusion", "axis_extrusion", "beam_axis_extrusion"].includes(kind)) {
      const profile = geometry.profile || {};
      const rawThickness = firstFinite(geometry.thickness_m, geometry.depth_m, profile.width_m, geometry.thickness, geometry.depth, profile.width);
      const thickness = geometry.thickness_m !== undefined || geometry.depth_m !== undefined ? rawThickness / scale : rawThickness;
      const axis = geometry.axis || { start: geometry.axis_start_m, end: geometry.axis_end_m };
      const polygon = axisPolygon(axis, thickness, scale);
      parts.push({ polygon, axis: polygon ? null : axisPoints(axis, scale), range, role: kind, surface: !polygon });
    } else if (["polygon_extrusion", "slab_extrusion", "boundary_extrusion"].includes(kind)) {
      parts.push({ polygon: polygonFromPoints(geometry.points || geometry.boundary || geometry.boundary_points_m, scale), range, role: kind, surface: false });
    } else if (["point_profile_extrusion", "profile_extrusion"].includes(kind)) {
      const profile = geometry.profile || {};
      const origin = geometry.origin || geometry.origin_m || (geometry.points || [])[0];
      const shape = String(profile.shape || profile.kind || "rectangle");
      const radius = firstFinite(profile.radius_m, finite(profile.diameter_m) ? profile.diameter_m / 2 : null, profile.radius);
      const width = firstFinite(profile.width_m, profile.width);
      const depth = firstFinite(profile.depth_m, profile.depth);
      const metricProfile = profile.radius_m !== undefined || profile.diameter_m !== undefined || profile.width_m !== undefined || profile.depth_m !== undefined;
      const profileScale = metricProfile ? 1 : scale;
      const polygon = shape === "circle"
        ? circleAt(origin, radius, profileScale)
        : rectangleAt(origin, width, depth, profileScale, geometry.rotation_radians);
      parts.push({ polygon, range, role: kind, surface: false });
    } else if (kind === "opening_assembly") {
      (geometry.representations || []).forEach((representation) => {
        const repRange = zRange(object, representation);
        const repScale = unitScale(representation.length_unit || geometry.length_unit);
        if (repScale === null) return;
        const axis = representation.axis || geometry.axis;
        const depthMeters = firstFinite(representation.depth_m, representation.thickness_m);
        const depth = finite(depthMeters) ? depthMeters / repScale : firstFinite(representation.depth, representation.thickness);
        const polygon = axisPolygon(axis, depth, repScale);
        parts.push({
          polygon,
          axis: polygon ? null : axisPoints(axis, repScale),
          range: repRange,
          role: representation.role || representation.kind || "opening",
          solid: Boolean(SOLID_PART_ROLES[representation.role]),
          surface: !polygon,
          status: representation.status || ""
        });
      });
      if (!parts.length) {
        parts.push({ axis: axisPoints(geometry.axis, scale), range, role: "opening", surface: true });
      }
    } else if (kind === "centerline_thickness") {
      const points = geometry.points || [];
      for (let index = 1; index < points.length; index += 1) {
        parts.push({
          polygon: axisPolygon({ start: points[index - 1], end: points[index] }, geometry.thickness, scale),
          range,
          role: kind,
          surface: false
        });
      }
    } else if (kind === "outline_polyline") {
      parts.push({ polygon: polygonFromPoints(geometry.points, scale), range, role: kind, surface: false });
    } else if (kind === "profile_at_point") {
      const profile = geometry.profile || {};
      const origin = (geometry.points || [])[0];
      const shape = String(profile.shape || "rectangle");
      const polygon = shape === "circle"
        ? circleAt(origin, profile.radius, scale)
        : rectangleAt(origin, profile.width, profile.depth, scale, geometry.rotation_radians);
      parts.push({ polygon, range, role: kind, surface: false });
    }
    return parts.filter((part) => (part.polygon && part.polygon.length >= 2) || (part.axis && part.axis.length >= 2));
  }

  function firstFinite() {
    for (let index = 0; index < arguments.length; index += 1) {
      if (finite(arguments[index])) return arguments[index];
    }
    return null;
  }

  function axisPoints(axis, scale) {
    if (!axis) return null;
    const start = point2(axis.start, scale);
    const end = point2(axis.end, scale);
    return start && end ? [start, end] : null;
  }

  function addPrism(mesh, polygon, range, surface) {
    if (!polygon || polygon.length < 2 || !range.complete) return;
    const z0 = range.bottom;
    const z1 = range.top;
    const bottom = polygon.map((point) => [point[0], point[1], z0]);
    const top = polygon.map((point) => [point[0], point[1], z1]);
    if (polygon.length >= 3) {
      if (!surface) mesh.faces.push(bottom.slice().reverse());
      mesh.faces.push(top);
    }
    const edgeCount = polygon.length >= 3 ? polygon.length : polygon.length - 1;
    for (let index = 0; index < edgeCount; index += 1) {
      const next = polygon.length >= 3 ? (index + 1) % polygon.length : index + 1;
      mesh.edges.push([bottom[index], bottom[next]]);
      mesh.edges.push([top[index], top[next]], [bottom[index], top[index]]);
      if (polygon.length >= 3 && !surface) {
        mesh.faces.push([bottom[index], bottom[next], top[next], top[index]]);
      }
    }
  }

  function addAxisSurface(mesh, axis, range) {
    if (!axis || axis.length < 2 || !range.complete) return;
    const z0 = range.bottom;
    const z1 = range.top;
    const a0 = [axis[0][0], axis[0][1], z0];
    const b0 = [axis[1][0], axis[1][1], z0];
    const a1 = [axis[0][0], axis[0][1], z1];
    const b1 = [axis[1][0], axis[1][1], z1];
    mesh.edges.push([a0, b0]);
    mesh.faces.push([a0, b0, b1, a1]);
    mesh.edges.push([a1, b1], [a0, a1], [b0, b1]);
  }

  function meshObject(object) {
    const mesh = { faces: [], edges: [], points: [], roles: [] };
    directGeometryParts(object).forEach((part) => {
      const beforeFaces = mesh.faces.length;
      if (part.polygon) addPrism(mesh, part.polygon, part.range, part.surface);
      else addAxisSurface(mesh, part.axis, part.range);
      for (let index = beforeFaces; index < mesh.faces.length; index += 1) mesh.roles[index] = part.role;
    });
    mesh.faces.forEach((face) => face.forEach((point) => mesh.points.push(point)));
    mesh.edges.forEach((edge) => edge.forEach((point) => mesh.points.push(point)));
    return mesh;
  }

  function objectBounds(object) {
    const points = meshObject(object).points;
    if (!points.length) return null;
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    points.forEach((point) => {
      for (let axis = 0; axis < 3; axis += 1) {
        min[axis] = Math.min(min[axis], point[axis]);
        max[axis] = Math.max(max[axis], point[axis]);
      }
    });
    return { min, max };
  }

  function mergeBounds(bounds) {
    const valid = (bounds || []).filter(Boolean);
    if (!valid.length) return null;
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    valid.forEach((item) => {
      for (let axis = 0; axis < 3; axis += 1) {
        min[axis] = Math.min(min[axis], item.min[axis]);
        max[axis] = Math.max(max[axis], item.max[axis]);
      }
    });
    return { min, max };
  }

  function selectionBounds(scene) {
    return mergeBounds(((scene && scene.objects) || []).map(objectBounds));
  }

  function layerId(solidType) {
    return LAYER_BY_SOLID_TYPE[String(solidType || "")] || "other";
  }

  function searchHaystack(object) {
    const display = (object && object.display) || {};
    const values = [
      object && object.scene_object_id,
      object && object.solid_id,
      display.mark,
      display.label
    ];
    (object && object.building_object_ids || []).forEach((item) => values.push(item));
    (object && object.candidate_group_ids || []).forEach((item) => values.push(item));
    return values;
  }

  function matchesSearch(object, query) {
    const needle = String(query || "").trim().toLowerCase();
    if (!needle) return true;
    return searchHaystack(object).some((item) => String(item || "").toLowerCase().includes(needle));
  }

  function recordObject(record) {
    if (!record) return null;
    return record.object ? record.object : record;
  }

  function visibleBounds(records) {
    return mergeBounds((records || []).map((record) => objectBounds(recordObject(record))).filter(Boolean));
  }

  function canonicalizeScope(token) {
    const raw = String(token || "").trim();
    if (raw === "building" || raw === "global") return "project";
    return raw;
  }

  function isWideScope(token) {
    const normalized = canonicalizeScope(token);
    return normalized === "project" || /^discipline:[a-z]+$/.test(normalized);
  }

  function firstPaintScopes(shardIndex, requestedScope, storeyHint) {
    const token = canonicalizeScope(requestedScope);
    const index = shardIndex || {};
    if (storeyHint) {
      if (token === "project") return [storeyHint];
      if (/^discipline:[a-z]+$/.test(token)) return [token + "+" + storeyHint];
    }
    const paints = (index.first_paint || {})[token];
    if (Array.isArray(paints) && paints.length) return paints.slice();
    return token ? [token] : [];
  }

  function lodDecision(input) {
    const objects = Number(input && input.objects) || 0;
    const faces = Number(input && input.faces) || 0;
    const objectLimit = Number(input && input.object_limit);
    const faceLimit = Number(input && input.face_limit);
    const objectBudget = objectLimit > 0 ? objectLimit : LOD_OBJECT_LIMIT;
    const faceBudget = faceLimit > 0 ? faceLimit : LOD_FACE_LIMIT;
    const degrade = objects > objectBudget || faces > faceBudget;
    return {
      hide_slabs: degrade,
      degrade: degrade,
      banner: degrade ? "已降载" : null,
      object_limit: objectBudget,
      face_limit: faceBudget
    };
  }

  function disciplineFillAlpha(object, visual, context) {
    if (context) return 0.12;
    if (visual === "void") return 0.3;
    if (visual === "outline" || visual === "omitted") return 0.04;
    if (object && object.discipline === "architecture") return 0.55;
    return 0.92;
  }

  function objectOnStorey(object, storey) {
    if (!storey) return true;
    const refs = (object && object.storey_refs) || [];
    return refs.indexOf(storey) >= 0;
  }

  function explodeOffsetZ(object, storeys, gap) {
    const refs = (object && object.storey_refs) || [];
    const list = storeys || [];
    for (let index = 0; index < list.length; index += 1) {
      if (refs.indexOf(list[index]) >= 0) return index * (gap == null ? EXPLODE_GAP_M : gap);
    }
    return 0;
  }

  function isAcceptedScope(scope) {
    const token = String(scope || "");
    return Boolean(LEGACY_SCOPES[token] || SCENE_SCOPE_RE.test(token) || OBJECT_SCOPE_RE.test(token));
  }

  const ELEVATION_KINDS = {
    elevation: true,
    level_elevation: true,
    bottom_elevation: true,
    top_elevation: true
  };

  function isElevationKind(kind) {
    return Boolean(ELEVATION_KINDS[kind]);
  }

  function scaledAnchor(anchor, scale) {
    if (!Array.isArray(anchor) || anchor.length < 2 || !finite(anchor[0]) || !finite(anchor[1])) return null;
    if (anchor.length === 2) return [anchor[0] * scale, anchor[1] * scale];
    if (!finite(anchor[2])) return null;
    return [anchor[0] * scale, anchor[1] * scale, anchor[2] * scale];
  }

  function anchorHasZ(anchor) {
    return Array.isArray(anchor) && anchor.length >= 3 && finite(anchor[2]);
  }

  function dimensionPrimitives(object) {
    const scale = unitScale((object.geometry || {}).length_unit);
    if (scale === null) return [];
    const objectZ = zRange(object, object.geometry || {});
    return (object.dimensions || []).map((dimension) => {
      const anchors = (dimension.anchors || []).map((anchor) => scaledAnchor(anchor, scale)).filter(Boolean);
      const elevation = isElevationKind(dimension.kind);
      const drawable = elevation
        ? anchors.length >= 1 && anchorHasZ(anchors[0])
        : objectZ.complete && anchors.length >= 2 && anchors.every((item) => item.length >= 3);
      return {
        kind: dimension.kind,
        symbol: dimension.symbol,
        value: dimension.value,
        unit: dimension.unit,
        status: dimension.status,
        derivation: dimension.derivation,
        evidence_refs: dimension.evidence_refs || [],
        anchors,
        label: formatDimension(dimension),
        drawable
      };
    }).filter((item) => item.drawable);
  }

  function objectRenderStatus(object) {
    if (!zRange(object, object.geometry || {}).complete) {
      return { drawable: false, code: "z_unresolved", label: "未展示：缺少可靠Z范围" };
    }
    const parts = directGeometryParts(object);
    if (!parts.length) {
      return { drawable: false, code: "geometry_unresolved", label: "未展示：缺少可绘制几何" };
    }
    return { drawable: true, code: "drawable", label: "可绘制" };
  }

  function dimensionRenderStatus(object, dimension) {
    if (dimension && (dimension.status === "unresolved" || dimension.value == null)) {
      return { drawable: false, code: "unresolved", label: "未绘制：尺寸未解析" };
    }
    const anchors = dimension && Array.isArray(dimension.anchors) ? dimension.anchors : [];
    if (isElevationKind(dimension && dimension.kind)) {
      if (anchors.length < 1) {
        return { drawable: false, code: "anchors_incomplete", label: "未绘制：尺寸锚点不足" };
      }
      if (!Array.isArray(anchors[0]) || anchors[0].length < 3 || !anchors[0].every(finite)) {
        return { drawable: false, code: "anchor_z_unresolved", label: "未绘制：缺可靠 Z" };
      }
      return { drawable: true, code: "drawable", label: "已按锚点绘制" };
    }
    if (!zRange(object, object.geometry || {}).complete) {
      return { drawable: false, code: "object_z_unresolved", label: "未绘制：对象缺少可靠Z范围" };
    }
    if (anchors.length < 2) {
      return { drawable: false, code: "anchors_incomplete", label: "未绘制：尺寸锚点不足" };
    }
    if (anchors.some((anchor) => !Array.isArray(anchor) || anchor.length < 3 || !anchor.every(finite))) {
      return { drawable: false, code: "anchor_z_unresolved", label: "未绘制：尺寸锚点缺少可靠Z" };
    }
    return { drawable: true, code: "drawable", label: "已按锚点绘制" };
  }

  function formatDimension(dimension) {
    if (!finite(dimension.value)) return `${dimension.symbol}：未解析`;
    const value = Math.abs(dimension.value) >= 100 ? dimension.value.toFixed(0) : Number(dimension.value.toFixed(3));
    return `${dimension.symbol} ${value} ${dimension.unit}`;
  }

  function containsConflict(value) {
    return /(conflict|ambiguous|disputed|冲突|歧义)/i.test(String(value || ""));
  }

  // True when every part of an `opening_assembly` is a solid piece (stair steps, footing plate
  // and slope steps): the member is drawn as a body whatever its render mode says.
  function isSolidAssembly(object) {
    const geometry = (object && object.geometry) || {};
    if ((geometry.kind || geometry.shape) !== "opening_assembly") return false;
    const representations = Array.isArray(geometry.representations) ? geometry.representations : [];
    return representations.length > 0 && representations.every((item) => item && SOLID_PART_ROLES[item.role]);
  }

  function visualState(object, context) {
    const fields = [object.status, object.geometry_status, object.z_status, object.identity_status];
    if (fields.some(containsConflict)) return "conflicted";
    if (!objectRenderStatus(object).drawable) return "omitted";
    if (context || object.render_mode === "ghost") return "context";
    if (object.render_mode === "void" && !isSolidAssembly(object)) return "void";
    if (object.render_mode === "outline") return "outline";
    if (object.render_mode === "skip" || String(object.geometry_status || "").startsWith("skipped")) return "omitted";
    return "solid";
  }

  function validateScene(scene) {
    if (!scene || !SCENE_SCHEMA_IDS[scene.schema_id]) throw new Error("不支持的 SceneBundle schema");
    if (!scene.request || !isAcceptedScope(scene.request.scope)) throw new Error("SceneBundle request.scope 无效");
    if (!Array.isArray(scene.objects) || !Array.isArray(scene.context_objects)) throw new Error("SceneBundle 对象数组缺失");
    const ids = new Set();
    scene.objects.concat(scene.context_objects).forEach((object) => {
      if (!object.scene_object_id) throw new Error("SceneObject 缺少 scene_object_id");
      if (ids.has(object.scene_object_id)) throw new Error(`SceneObject id 重复：${object.scene_object_id}`);
      ids.add(object.scene_object_id);
    });
    return scene;
  }

  return Object.freeze({
    VERSION,
    DISTANT_ZOOM,
    EXPLODE_GAP_M,
    LOD_FACE_LIMIT,
    LOD_OBJECT_LIMIT,
    canonicalizeScope,
    directGeometryParts,
    dimensionRenderStatus,
    dimensionPrimitives,
    disciplineFillAlpha,
    explodeOffsetZ,
    firstPaintScopes,
    formatDimension,
    isSolidAssembly,
    isWideScope,
    layerId,
    lodDecision,
    matchesSearch,
    mergeBounds,
    meshObject,
    objectBounds,
    objectOnStorey,
    objectRenderStatus,
    selectionBounds,
    unitScale,
    validateScene,
    visibleBounds,
    visualState
  });
});
