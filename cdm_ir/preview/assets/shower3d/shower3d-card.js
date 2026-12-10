// 3D_Shower component card: maps a scene object (with or without the component-card fields the
// assembly puts under `display`) to what the info card shows, and to what goes back to the host
// when the user asks for the source drawing. Pure data in, pure data out; missing fields stay
// missing ("—"), nothing is guessed.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  root.CDMIR3DCard = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // Layer groups of the category filter, in legend order. `layer` is the token of the `layers=`
  // URL parameter; `aliases` are the names a scene may put in display.layer_group.
  const GROUPS = [
    { id: "structure", label: "主体结构", layer: "", aliases: ["主体结构", "主体", "结构"] },
    { id: "foundation", label: "基础", layer: "foundation", aliases: ["基础"] },
    { id: "stair", label: "楼梯", layer: "stairs", aliases: ["楼梯"] },
    { id: "post_pour", label: "后浇带", layer: "post_pour", aliases: ["后浇带"] },
    { id: "opening", label: "洞口", layer: "openings", aliases: ["洞口"] },
    { id: "other", label: "其他", layer: "other", aliases: ["其他", "其它"] }
  ];
  const GROUP_BY_ID = {};
  const GROUP_BY_ALIAS = {};
  GROUPS.forEach((group) => {
    GROUP_BY_ID[group.id] = group;
    group.aliases.concat([group.id, group.layer]).forEach((alias) => { if (alias) GROUP_BY_ALIAS[alias] = group; });
  });

  // Family → label, colour (sRGB), the layer token and the layer group it belongs to when the
  // scene does not say (display.layer_group). Order is the legend order. `concrete` is the colour
  // of the structural look: light concrete greys that differ by a faint hue only. `depth` settles faces
  // that lie in one plane: 0 gives way (slab, raft), 2 shows on top (a strip cast in a slab, a
  // pit in the raft), so a beam flush with its slab stays visible and pickable from above.
  const FAMILIES = [
    { id: "column", label: "柱", color: "#e3a857", concrete: "#b9b2a7", layer: "columns", group: "structure", depth: 1 },
    { id: "beam", label: "梁", color: "#5aa9e6", concrete: "#bfc5cb", layer: "beams", group: "structure", depth: 1 },
    { id: "slab", label: "板", color: "#b9c6d3", concrete: "#d9d8d3", layer: "slabs", group: "structure", depth: 0 },
    { id: "wall", label: "墙", color: "#86c79a", concrete: "#b3b6ae", layer: "walls", group: "structure", depth: 1 },
    { id: "wall_column", label: "墙柱", color: "#d7829b", concrete: "#b8aca6", layer: "columns", group: "structure", depth: 1 },
    { id: "wall_beam", label: "墙梁", color: "#6fd0c5", concrete: "#b5c2c0", layer: "beams", group: "structure", depth: 1 },
    { id: "raft", label: "筏板", color: "#8f7d6b", concrete: "#a39d94", layer: "foundation", group: "foundation", depth: 0 },
    { id: "footing", label: "独立基础", color: "#c79a62", concrete: "#ada393", layer: "foundation", group: "foundation", depth: 1 },
    { id: "sump", label: "集水坑", color: "#5f7fa6", concrete: "#98a1ab", layer: "foundation", group: "foundation", depth: 2 },
    { id: "foundation_beam", label: "基础梁", color: "#a6714b", concrete: "#a89c90", layer: "foundation", group: "foundation", depth: 1 },
    { id: "stair", label: "楼梯", color: "#b99cf0", concrete: "#cdc6d2", layer: "stairs", group: "stair", depth: 1 },
    { id: "post_pour_strip", label: "后浇带", color: "#f0d264", concrete: "#d6cfa9", layer: "post_pour", group: "post_pour", depth: 2 },
    { id: "opening", label: "洞口", color: "#57dfcf", concrete: "#a9c9c4", layer: "openings", group: "opening", depth: 1 },
    { id: "other", label: "其他", color: "#9aa7b8", concrete: "#b4b8bd", layer: "other", group: "other", depth: 1 }
  ];
  const FAMILY_BY_ID = {};
  FAMILIES.forEach((family) => { FAMILY_BY_ID[family.id] = family; });
  // Parts of an `opening_assembly` that are solid pieces of a member, not openings.
  const PART_ROLES = {
    stair_step: "踏步",
    footing_plate: "底板",
    footing_slope_step: "坡面台阶"
  };
  const STAIR_PARTS = { flight: "梯段", landing: "平台" };
  const INDICATIVE_TAG = "示意（待确认）";
  const FAMILY_BY_SOLID_TYPE = {
    wall_leaf: "wall",
    door_void: "opening",
    window_void: "opening",
    opening_void: "opening",
    beam: "beam",
    column: "column",
    slab: "slab"
  };
  const VERIFICATION = {
    rule: { label: "规则读取", tone: "good" },
    model_verified: { label: "模型识别·代码已核对", tone: "good" },
    model_cross_sheet: { label: "跨图已核对", tone: "good" },
    lead: { label: "线索（未核对）", tone: "warn" }
  };
  // Review finding severity tiers, ordered highest to lowest.
  // `code` (0..3) is packed into bits 3..4 of the WebGL state texture's style byte.
  const SEVERITIES = ["critical", "high", "medium", "low"];
  const SEVERITY_INFO = {
    critical: {
      id: "critical",
      code: 3,
      label: "严重",
      color: "#d91f36",
      pill: "rgba(176, 22, 38, 0.94)",
      shadow: "rgba(120, 12, 22, 0.42)",
      outline: [0.92, 0.18, 0.26, 0.96]
    },
    high: {
      id: "high",
      code: 2,
      label: "高",
      color: "#e54832",
      pill: "rgba(194, 48, 30, 0.94)",
      shadow: "rgba(128, 26, 16, 0.38)",
      outline: [0.94, 0.33, 0.24, 0.94]
    },
    medium: {
      id: "medium",
      code: 1,
      label: "中",
      color: "#cf8b14",
      pill: "rgba(164, 108, 14, 0.92)",
      shadow: "rgba(104, 68, 8, 0.34)",
      outline: [0.84, 0.60, 0.14, 0.80]
    },
    low: {
      id: "low",
      code: 0,
      label: "低",
      color: "#467ec0",
      pill: "rgba(46, 92, 148, 0.92)",
      shadow: "rgba(24, 56, 94, 0.32)",
      outline: [0.33, 0.57, 0.83, 0.76]
    }
  };
  const SEVERITY_ALIAS = {
    critical: "critical",
    p0: "critical",
    high: "high",
    major: "high",
    p1: "high",
    medium: "medium",
    moderate: "medium",
    p2: "medium",
    low: "low",
    minor: "low",
    info: "low",
    p3: "low"
  };

  function normalizeSeverity(value) {
    const folded = text(value).toLowerCase();
    return SEVERITY_ALIAS[folded] || "medium";
  }

  function severityInfo(value) {
    return SEVERITY_INFO[normalizeSeverity(value)];
  }

  function highestSeverity(findings) {
    if (!Array.isArray(findings) || !findings.length) return "";
    let best = null;
    findings.forEach((item) => {
      const info = severityInfo(item && typeof item === "object" ? item.severity : item);
      if (!best || info.code > best.code) best = info;
    });
    return best ? best.id : "";
  }
  const RELATION_LABELS = {
    supported_by: "支承于",
    frames_into: "搭接到",
    hosted_by: "附着于",
    part_of: "属于",
    supports: "支承",
    hosts: "承载"
  };
  // The fields the owner's scoring names for the card, in display order.
  const CARD_FIELDS = [
    "family", "mark", "section", "bottom", "top", "anchor", "relations",
    "source_drawings", "handles", "verification", "review_findings"
  ];

  function finite(value) {
    return typeof value === "number" && Number.isFinite(value);
  }

  function text(value) {
    return value == null ? "" : String(value).trim();
  }

  function isPlainObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  function hexToRgb(hex) {
    const value = parseInt(String(hex).slice(1), 16);
    return [(value >> 16) & 255, (value >> 8) & 255, value & 255];
  }

  function familyOf(object) {
    const display = (object && object.display) || {};
    const named = text(display.family) || text(object && object.component_class);
    if (named && FAMILY_BY_ID[named]) return named;
    const mapped = FAMILY_BY_SOLID_TYPE[text(object && object.solid_type)];
    if (mapped) return mapped;
    if (named) return "other";
    return FAMILY_BY_ID[text(object && object.solid_type)] ? text(object.solid_type) : "other";
  }

  function familyInfo(id) {
    return FAMILY_BY_ID[id] || FAMILY_BY_ID.other;
  }

  function familyLabel(object) {
    const display = (object && object.display) || {};
    return text(display.family_label) || familyInfo(familyOf(object)).label;
  }

  // The layer group of a member: what the scene says (display.layer_group), else its family's.
  function groupOf(object) {
    const display = (object && object.display) || {};
    const named = text(display.layer_group);
    if (named && GROUP_BY_ALIAS[named]) return GROUP_BY_ALIAS[named].id;
    return familyInfo(familyOf(object)).group;
  }

  function groupInfo(id) {
    return GROUP_BY_ID[id] || GROUP_BY_ID.other;
  }

  // A member drawn for orientation only (display.indicative): {label, basis, evidence} or null.
  // The owner's rule: such members are drawn, translucent, and marked as awaiting confirmation.
  function indicativeOf(object) {
    const raw = object && object.display ? object.display.indicative : null;
    if (!raw) return null;
    if (raw === true) return { label: "", basis: "", evidence: [], value_m: null };
    if (typeof raw === "string") return raw.trim() ? { label: raw.trim(), basis: "", evidence: [], value_m: null } : null;
    if (!isPlainObject(raw)) return null;
    const evidence = [];
    (Array.isArray(raw.evidence) ? raw.evidence : []).forEach((entry) => {
      if (!isPlainObject(entry) || !text(entry.drawing_id)) return;
      evidence.push({ drawing_id: text(entry.drawing_id), handles: (Array.isArray(entry.handles) ? entry.handles : []).map(text).filter(Boolean) });
    });
    // value_m: the elevation the indicative end was drawn at, when the builder gives it
    return { label: text(raw.label) || text(raw.note), basis: text(raw.basis), evidence: evidence, value_m: finite(raw.value_m) ? raw.value_m : null };
  }

  // Solid pieces of a multi-part member (stair steps, the plate and slope steps of a pad
  // footing): [{role, label, count}], empty for one-piece members and for real openings.
  function partsOf(object) {
    const geometry = (object && object.geometry) || {};
    if (text(geometry.kind || geometry.shape) !== "opening_assembly") return [];
    const counts = {};
    const order = [];
    (Array.isArray(geometry.representations) ? geometry.representations : []).forEach((item) => {
      const role = text(item && item.role);
      if (!PART_ROLES[role]) return;
      if (!counts[role]) { counts[role] = 0; order.push(role); }
      counts[role] += 1;
    });
    return order.map((role) => ({ role: role, label: PART_ROLES[role], count: counts[role] }));
  }

  function verificationOf(object) {
    const source = isPlainObject(object && object.display && object.display.source) ? object.display.source : {};
    const code = text(source.verification);
    if (!code) return null;
    const known = VERIFICATION[code];
    return { code: code, label: text(source.verification_label) || (known ? known.label : code), tone: known ? known.tone : "" };
  }

  // Leads are shown as a translucent hint layer, never as solid members.
  function isLead(object) {
    const verification = verificationOf(object);
    return Boolean(verification && verification.code === "lead") || text(object && object.render_mode) === "ghost";
  }

  function formatMillimetres(value) {
    return finite(value) ? String(Math.round(value * 10) / 10).replace(/\.0$/, "") : text(value);
  }

  function formatElevation(value) {
    if (!finite(value)) return "";
    return (value > 0 ? "+" : value < 0 ? "−" : "±") + Math.abs(value).toFixed(3);
  }

  function formatSize(value) {
    return finite(value) ? String(Math.round(value * 100) / 100) : "";
  }

  function sizePair(pair) {
    return Array.isArray(pair) && finite(pair[0]) && finite(pair[1]) ? formatSize(pair[0]) + "×" + formatSize(pair[1]) : "";
  }

  // Section text of the foundation and detail members, whose sizes are not a plain b×h: pad
  // footings (plan, plate and slope heights, top outline), pits, post-pour strips, stair flights
  // (treads and risers) and landings. "" when the scene gives none of these.
  function familySection(object, family) {
    const display = (object && object.display) || {};
    const section = isPlainObject(display.section) ? display.section : {};
    const params = isPlainObject(display.params) ? display.params : {};
    const read = isPlainObject(params.section_mm) ? params.section_mm : {};
    const first = function () { return Array.prototype.slice.call(arguments).find(finite); };
    const parts = [];
    if (family === "footing") {
      const plan = sizePair((Array.isArray(section.plan_sizes_mm) ? section.plan_sizes_mm : [])[0]) || sizePair([read.a, read.b]);
      if (plan) parts.push(plan);
      const stated = Array.isArray(section.h_mm) ? section.h_mm : Array.isArray(read.h_mm) ? read.h_mm : [];
      const heights = stated.filter(finite);
      const form = text(section.form) || text(read.form);
      const total = finite(section.h_total_mm) ? section.h_total_mm : heights.reduce((sum, value) => sum + value, 0);
      if (form === "sloped" && heights.length >= 2) parts.push("坡形 h1/h2 " + heights.map(formatSize).join("/") + "，总高 " + formatSize(total));
      else if (heights.length >= 2) parts.push("阶形 " + heights.map(formatSize).join("+") + "，总高 " + formatSize(total));
      else if (total) parts.push("高 " + formatSize(total));
      const top = sizePair((Array.isArray(section.top_sizes_mm) ? section.top_sizes_mm : [])[0]);
      if (top) parts.push("顶面 " + top);
    } else if (family === "sump") {
      const plan = sizePair([first(section.a_mm, read.a), first(section.b_mm, read.b)]);
      const depth = first(section.depth_mm, read.depth);
      if (plan) parts.push(plan);
      if (finite(depth)) parts.push("深 " + formatSize(depth));
    } else if (family === "post_pour_strip") {
      const width = first(section.width_mm, read.width);
      const thickness = first(section.thickness_mm, read.thickness);
      if (finite(width)) parts.push("宽 " + formatSize(width));
      if (finite(thickness)) parts.push("厚 " + formatSize(thickness));
    } else if (family === "stair") {
      const shape = Array.isArray(section.shapes) && isPlainObject(section.shapes[0]) ? section.shapes[0] : {};
      const treads = first(read.treads, shape.treads);
      const tread = first(read.tread, shape.tread_mm);
      const risers = first(read.risers, shape.risers);
      const riser = first(read.riser, shape.riser_mm);
      const width = first(section.width_mm, read.width);
      const thickness = first(section.thickness_mm, read.thickness);
      if (finite(treads) && finite(tread)) parts.push("踏步 " + treads + "×" + formatSize(tread));
      if (finite(risers) && finite(riser)) parts.push("踢面 " + risers + "×" + formatSize(riser));
      if (finite(width)) parts.push("宽 " + formatSize(width));
      if (finite(thickness)) parts.push("厚 " + formatSize(thickness));
    }
    return parts.join("，");
  }

  // Section text from the type card (`display.section`), else from the instance parameters, else
  // read off the drawn geometry (flagged as such).
  function sectionOf(object) {
    const display = (object && object.display) || {};
    const special = familySection(object, familyOf(object));
    if (special) return { value: special + (/[0-9]$/.test(special) ? " mm" : ""), derived: false };
    const fromDict = (section, sizesOnly) => {
      if (typeof section === "string" && section.trim()) return section.trim();
      if (!isPlainObject(section)) return "";
      const b = [section.b_mm, section.b, section.width_mm, section.width].find(finite);
      const h = [section.h_mm, section.h, section.depth_mm, section.height_mm, section.depth].find(finite);
      const t = [section.thickness_mm, section.thickness, section.t_mm].find(finite);
      const d = [section.diameter_mm, section.d_mm, section.diameter].find(finite);
      const parts = [];
      if (finite(b) && finite(h)) parts.push(formatMillimetres(b) + "×" + formatMillimetres(h));
      else if (finite(d)) parts.push("Φ" + formatMillimetres(d));
      if (finite(t)) parts.push("厚 " + formatMillimetres(t));
      if (!parts.length && text(section.text)) parts.push(text(section.text));
      if (!parts.length && !sizesOnly) {
        Object.keys(section).forEach((key) => {
          const value = section[key];
          if (value == null || isPlainObject(value) || Array.isArray(value)) return;
          parts.push(key + "=" + value);
        });
      }
      return parts.join("，");
    };
    // The instance parameters are a mixed bag: only take real sizes from them, never a key dump.
    const stated = fromDict(display.section) || fromDict(display.params && display.params.section) || fromDict(display.params, true);
    if (stated) return { value: stated + (/[0-9]$/.test(stated) ? " mm" : ""), derived: false };
    const geometry = (object && object.geometry) || {};
    const profile = geometry.profile || {};
    const width = [profile.width_m, profile.width].find(finite);
    const depth = [profile.depth_m, profile.depth].find(finite);
    const scale = profile.width_m !== undefined || profile.depth_m !== undefined ? 1000 : 1;
    if (finite(width) && finite(depth)) {
      return { value: formatMillimetres(width * scale) + "×" + formatMillimetres(depth * scale) + " mm（按几何）", derived: true };
    }
    const thickness = [geometry.thickness_m, geometry.depth_m].find(finite);
    if (finite(thickness)) return { value: "厚 " + formatMillimetres(thickness * 1000) + " mm（按几何）", derived: true };
    const family = familyOf(object);
    const flat = family === "slab" || family === "raft" || family === "post_pour_strip"
      || (family === "stair" && text(display.params && display.params.part) === "landing");
    if (flat && finite(object.z_top_m) && finite(object.z_bottom_m)) {
      return { value: "厚 " + formatMillimetres((object.z_top_m - object.z_bottom_m) * 1000) + " mm（按几何）", derived: true };
    }
    return { value: "", derived: false };
  }

  // One end of the member: the symbolic statement first (level name, offset), then the solved value.
  function verticalEnd(object, which) {
    const display = (object && object.display) || {};
    const end = isPlainObject(display.vertical) && isPlainObject(display.vertical[which]) ? display.vertical[which] : null;
    const drawn = which === "bottom" ? object && object.z_bottom_m : object && object.z_top_m;
    const missing = ((object && object.missing_fields) || []).some((item) => String(item).indexOf(which) === 0);
    if (end) {
      const parts = [];
      const symbol = text(end.symbol);
      if (symbol) parts.push(symbol + (finite(end.offset_mm) && end.offset_mm ? (end.offset_mm > 0 ? " +" : " −") + Math.abs(end.offset_mm) + " mm" : ""));
      if (finite(end.value_m)) parts.push(formatElevation(end.value_m) + " m");
      // An end drawn at an indicative value says so in the value itself, not only in the note.
      else if (finite(end.drawn_to_m)) parts.push((end.indicative ? "未解，示意画到 " : "未解，画到 ") + formatElevation(end.drawn_to_m) + " m");
      else if (finite(drawn)) parts.push((end.indicative ? "未解，示意画到 " : "未解，画到 ") + formatElevation(drawn) + " m");
      const status = text(end.status);
      const unresolved = !finite(end.value_m) || /unresolved|assumed|bound/i.test(status);
      return { value: parts.join(" = ") || "", status: status, note: text(end.note) || text(end.basis), unresolved: unresolved, indicative: Boolean(end.indicative) };
    }
    if (!finite(drawn)) return { value: "", status: "", note: "", unresolved: true };
    const assumed = /assum/i.test(text(object.z_status)) && which === "bottom";
    return {
      value: formatElevation(drawn) + " m" + (assumed ? "（假定）" : missing ? "（未解）" : ""),
      status: text(object.z_status),
      note: "",
      unresolved: assumed || missing
    };
  }

  function anchorOf(object) {
    const display = (object && object.display) || {};
    const anchor = display.anchor;
    if (typeof anchor === "string") return anchor.trim();
    if (!isPlainObject(anchor)) return "";
    if (text(anchor.text)) return text(anchor.text);
    const parts = [];
    if (text(anchor.grid)) parts.push(text(anchor.grid));
    const dx = [anchor.offset_x_mm, anchor.dx_mm].find(finite);
    const dy = [anchor.offset_y_mm, anchor.dy_mm].find(finite);
    if (finite(dx) || finite(dy)) parts.push("偏移 x " + formatMillimetres(dx || 0) + "，y " + formatMillimetres(dy || 0) + " mm");
    return parts.join(" ");
  }

  function relationsOf(object) {
    const relations = (object && object.display && object.display.relations) || {};
    if (!isPlainObject(relations)) return [];
    const out = [];
    Object.keys(relations).forEach((kind) => {
      const targets = (Array.isArray(relations[kind]) ? relations[kind] : [relations[kind]]).map(text).filter(Boolean);
      if (targets.length) out.push({ kind: kind, label: RELATION_LABELS[kind] || kind, targets: targets });
    });
    return out;
  }

  // Source drawings and CAD handles. Component cards carry them under display.source; older
  // scenes only have a loose `source` or evidence refs of the form cad-entity:<drawing>:<handle>.
  function sourceOf(object) {
    const display = (object && object.display) || {};
    const source = isPlainObject(display.source) ? display.source : {};
    const loose = isPlainObject(object && object.source) ? object.source : {};
    const drawingIds = [];
    const labels = {};
    const add = (id, label) => {
      const token = text(id);
      if (!token) return;
      if (drawingIds.indexOf(token) < 0) drawingIds.push(token);
      if (label && !labels[token]) labels[token] = text(label);
    };
    const ids = Array.isArray(source.drawing_ids) ? source.drawing_ids : [];
    const named = Array.isArray(source.drawings) ? source.drawings : [];
    ids.forEach((id, index) => add(id, named[index]));
    if (!ids.length) named.forEach((item) => {
      const match = /\(([^()]+)\)\s*$/.exec(text(item));
      add(match ? match[1] : item, item);
    });
    add(loose.drawing_id);
    (Array.isArray(loose.drawing_ids) ? loose.drawing_ids : []).forEach((id) => add(id));
    const handles = [];
    const addHandle = (value) => {
      const token = text(value);
      if (token && handles.indexOf(token) < 0) handles.push(token);
    };
    (Array.isArray(source.handles) ? source.handles : []).forEach(addHandle);
    (Array.isArray(loose.handles) ? loose.handles : []).forEach(addHandle);
    ((object && object.evidence_refs) || []).forEach((ref) => {
      const match = /^cad-entity:([^:]+):([^:]+)$/.exec(text(ref));
      if (!match) return;
      add(match[1]);
      addHandle(match[2]);
    });
    const facts = (Array.isArray(source.facts) ? source.facts : []).map(text).filter(Boolean);
    if (!facts.length && text(loose.fact)) facts.push(text(loose.fact));
    return {
      drawings: drawingIds.map((id) => ({ drawing_id: id, label: labels[id] || id })),
      handles: handles,
      handles_total: finite(source.handles_total) ? source.handles_total : handles.length,
      facts: facts,
      tool: text(source.tool),
      view_keys: (Array.isArray(source.view_keys) ? source.view_keys : []).map(text).filter(Boolean),
      corroborated_by: Array.isArray(source.corroborated_by) ? source.corroborated_by : []
    };
  }

  // What the host needs to open the drawing and highlight the member's entities.
  function sourceJump(object, drawingId) {
    const source = sourceOf(object);
    const wanted = text(drawingId) || (source.drawings[0] && source.drawings[0].drawing_id) || "";
    if (!wanted) return null;
    const display = (object && object.display) || {};
    return {
      type: "cdm-shower3d-open-source",
      scene_object_id: text(object.scene_object_id),
      component_id: text(display.component_id) || text(object.scene_object_id),
      drawing_id: wanted,
      drawing_ids: source.drawings.map((item) => item.drawing_id),
      handles: source.handles.slice(),
      label: text(display.mark) || text(display.label),
      family: familyOf(object)
    };
  }

  // The same message for the drawing entities the note of an indicative member cites.
  function evidenceJump(object, entry) {
    if (!isPlainObject(entry) || !text(entry.drawing_id)) return null;
    const display = (object && object.display) || {};
    return {
      type: "cdm-shower3d-open-source",
      scene_object_id: text(object && object.scene_object_id),
      component_id: text(display.component_id) || text(object && object.scene_object_id),
      drawing_id: text(entry.drawing_id),
      drawing_ids: [text(entry.drawing_id)],
      handles: (Array.isArray(entry.handles) ? entry.handles : []).map(text).filter(Boolean),
      label: text(display.mark) || text(display.label),
      family: familyOf(object)
    };
  }

  function normalizeFinding(item, kind, index) {
    if (item == null) return null;
    if (typeof item === "string") {
      const body = item.trim();
      if (!body) return null;
      const split = /^([A-Za-z0-9_.-]+):\s*(.*)$/.exec(body);
      return { kind: kind, id: kind + ":" + index, code: split ? split[1] : "", title: split && split[2] ? split[2] : body, severity: "", status: "", drawing_id: "" };
    }
    if (!isPlainObject(item)) return null;
    const title = text(item.title) || text(item.summary) || text(item.message) || text(item.text) || text(item.detail) || text(item.code);
    if (!title) return null;
    const cited = findingEvidence(item)[0];
    return {
      kind: kind,
      id: text(item.finding_id) || text(item.id) || kind + ":" + index,
      code: text(item.code),
      title: title,
      severity: text(item.severity) || text(item.level),
      status: text(item.status),
      drawing_id: text(item.drawing_id) || (cited ? cited.drawing_id : "")
    };
  }

  // Where a finding points on the drawings: [{drawing_id, handles}] from `evidence`, or from the
  // finding's own drawing_id and handles.
  function findingEvidence(item) {
    const out = [];
    const add = (drawingId, handles) => {
      const drawing = text(drawingId);
      const list = (Array.isArray(handles) ? handles : []).map(text).filter(Boolean);
      if (drawing && list.length) out.push({ drawing_id: drawing, handles: list });
    };
    if (!isPlainObject(item)) return out;
    (Array.isArray(item.evidence) ? item.evidence : []).forEach((entry) => {
      if (isPlainObject(entry)) add(entry.drawing_id, entry.handles);
    });
    add(item.drawing_id, item.handles);
    return out;
  }

  function sourceKey(drawingId, handle) {
    return text(drawingId) + "\u0001" + text(handle).toUpperCase();
  }

  // The (drawing, CAD handle) pairs a member was read from, as keys for joining with findings.
  function sourceKeys(object) {
    const source = sourceOf(object);
    const seen = new Set();
    const keys = [];
    const push = (drawingId, handle) => {
      const did = text(drawingId);
      const h = text(handle);
      if (!did || !h) return;
      const key = sourceKey(did, h);
      if (seen.has(key)) return;
      seen.add(key);
      keys.push(key);
    };
    source.drawings.forEach((drawing) => {
      source.handles.forEach((handle) => push(drawing.drawing_id, handle));
    });
    source.corroborated_by.forEach((entry) => {
      if (!isPlainObject(entry) || !text(entry.drawing_id)) return;
      const cid = text(entry.drawing_id);
      (Array.isArray(entry.handles) ? entry.handles : []).forEach((handle) => push(cid, handle));
      source.handles.forEach((handle) => push(cid, handle));
    });
    return keys;
  }

  // Review findings (from the plan review) and assembly issues (found while placing the member).
  function findingsOf(object, extra) {
    const display = (object && object.display) || {};
    const out = [];
    (Array.isArray(display.review_findings) ? display.review_findings : []).forEach((item, index) => {
      const finding = normalizeFinding(item, "review", index);
      if (finding) out.push(finding);
    });
    (extra || []).forEach((item, index) => {
      const finding = normalizeFinding(item, "review", "x" + index);
      if (finding && !out.some((other) => other.id === finding.id)) out.push(finding);
    });
    (Array.isArray(display.issues) ? display.issues : []).forEach((item, index) => {
      const finding = normalizeFinding(item, "assembly", index);
      if (finding) out.push(finding);
    });
    return out;
  }

  // Scene- or host-level findings → map of scene object id → findings. A finding names its
  // members directly ({component_ids | scene_object_ids | building_object_ids}; `resolve` turns
  // any of those ids into a scene object id, or "") or through the drawing entities it cites
  // ({evidence: [{drawing_id, handles}]}; `bySource(key)` lists the scene objects read from that
  // entity, keys as in sourceKeys). A finding that names members is not also joined by entity.
  function indexFindings(findings, resolve, bySource) {
    const map = new Map();
    const attach = (id, item) => {
      if (!id) return;
      if (!map.has(id)) map.set(id, []);
      if (map.get(id).indexOf(item) < 0) map.get(id).push(item);
    };
    (Array.isArray(findings) ? findings : []).forEach((item) => {
      if (!isPlainObject(item)) return;
      const targets = []
        .concat(item.component_ids || [], item.scene_object_ids || [], item.building_object_ids || [], item.object_ids || [])
        .concat(item.component_id ? [item.component_id] : [], item.scene_object_id ? [item.scene_object_id] : []);
      targets.forEach((target) => attach(resolve ? resolve(text(target)) : text(target), item));
      if (targets.length || typeof bySource !== "function") return;
      findingEvidence(item).forEach((entry) => {
        entry.handles.forEach((handle) => {
          (bySource(sourceKey(entry.drawing_id, handle)) || []).forEach((id) => attach(id, item));
        });
      });
    });
    return map;
  }

  function titleOf(object) {
    const display = (object && object.display) || {};
    return text(display.label) || text(display.mark) || text(object && object.solid_type) || text(object && object.scene_object_id);
  }

  // The card: one row per field. `present` is false when the scene has no value for the field.
  const MATERIAL_REASONS = {
    grade_not_stated_for_stairs: "总说明未写楼梯的混凝土等级",
    per_general_notes_detail_not_read: "按总说明详图，详图未读"
  };

  // Concrete grade and the like. The scene gives either a text or a record with the grade, the
  // row of the material table it was read from, and a status; an unresolved one says why.
  function materialOf(material) {
    if (!isPlainObject(material)) return { value: text(material), note: "", unresolved: false };
    const grades = [text(material.concrete), text(material.grade), text(material.impermeability) ? "抗渗 " + text(material.impermeability) : "", text(material.rebar)].filter(Boolean);
    const reason = text(material.reason);
    if (!grades.length && text(material.status) === "unresolved") {
      return { value: "未写明", note: MATERIAL_REASONS[reason] || reason, unresolved: true };
    }
    if (!grades.length) {
      const skip = { basis: true, drawing_id: true, handles: true, status: true, reason: true };
      const rest = Object.keys(material).filter((key) => !skip[key]).map((key) => material[key]).filter((value) => value != null && typeof value !== "object").map(String);
      return { value: rest.join(" "), note: "", unresolved: false };
    }
    const row = text(material.row_text);
    return { value: grades.join(" · "), note: row ? "材料表「" + row + "」一行" : "", unresolved: text(material.status) === "unresolved" };
  }

  function cardModel(object, context) {
    const options = context || {};
    const display = (object && object.display) || {};
    const family = familyOf(object);
    const section = sectionOf(object);
    const bottom = verticalEnd(object, "bottom");
    const top = verticalEnd(object, "top");
    const anchor = anchorOf(object);
    const relations = relationsOf(object);
    const source = sourceOf(object);
    const verification = verificationOf(object);
    const findings = findingsOf(object, options.findings);
    const review = findings.filter((item) => item.kind === "review");
    const assembly = findings.filter((item) => item.kind === "assembly");
    const labelOf = typeof options.labelOf === "function" ? options.labelOf : () => "";
    const mark = text(display.mark);
    const material = materialOf(display.material);
    const height = finite(object.z_top_m) && finite(object.z_bottom_m) ? object.z_top_m - object.z_bottom_m : null;
    const indicative = indicativeOf(object);
    const parts = partsOf(object);
    const params = isPlainObject(display.params) ? display.params : {};
    const geometry = (object && object.geometry) || {};
    const partName = [text(params.stair), STAIR_PARTS[text(params.part)] || ""].filter(Boolean).join(" · ");
    const representation = text(isPlainObject(params.representation) ? params.representation.note : "")
      || text(isPlainObject(geometry.stair_flight) ? geometry.stair_flight.note : "")
      || text(isPlainObject(geometry.footing_slope) ? geometry.footing_slope.note : "");
    const group = groupInfo(groupOf(object));
    const fields = [
      { key: "indicative", label: "示意", value: indicative ? INDICATIVE_TAG + (indicative.label ? "：" + indicative.label : "") : "", present: Boolean(indicative), optional: true, warn: true, note: indicative ? indicative.basis : "" },
      { key: "family", label: "类别", value: familyLabel(object), present: true },
      { key: "part", label: "部位", value: partName, present: Boolean(partName), optional: true },
      { key: "layer_group", label: "图层", value: group.label, present: group.id !== "structure" && group.label !== familyLabel(object), optional: true },
      { key: "mark", label: "编号", value: mark, present: Boolean(mark) },
      { key: "type_id", label: "类型", value: text(display.type_id), present: Boolean(text(display.type_id)), optional: true },
      { key: "section", label: "截面", value: section.value, present: Boolean(section.value), derived: section.derived },
      { key: "material", label: "材料", value: material.value, present: Boolean(material.value), optional: true, warn: material.unresolved, note: material.note },
      { key: "bottom", label: "底标高", value: bottom.value, present: Boolean(bottom.value), warn: bottom.unresolved, note: bottom.note },
      { key: "top", label: "顶标高", value: top.value, present: Boolean(top.value), warn: top.unresolved, note: top.note },
      { key: "height", label: family === "slab" || family === "raft" || family === "post_pour_strip" ? "厚度" : "高度", value: finite(height) ? (Math.round(height * 1000) / 1000) + " m" : "", present: finite(height), optional: true },
      { key: "parts", label: "组成", value: parts.map((part) => part.label + " " + part.count).join(" + "), present: parts.length > 0, optional: true },
      { key: "representation", label: "表示方式", value: representation, present: Boolean(representation), optional: true },
      { key: "anchor", label: "轴网位置", value: anchor, present: Boolean(anchor) },
      { key: "storeys", label: "楼层", value: ((object && object.storey_refs) || []).map((ref) => String(ref).replace(/^storey:/, "")).join("、"), present: Boolean((object && object.storey_refs || []).length), optional: true },
      {
        key: "relations", label: "关系", present: relations.length > 0,
        value: relations.map((item) => item.label + " " + item.targets.map((id) => labelOf(id) || id).join("、")).join("；")
      },
      { key: "source_drawings", label: "来源图", value: source.drawings.map((item) => item.label).join("、"), present: source.drawings.length > 0 },
      {
        key: "handles", label: "句柄", present: source.handles.length > 0,
        value: source.handles.join(" ") + (source.handles_total > source.handles.length ? " …共 " + source.handles_total : "")
      },
      { key: "verification", label: "核对状态", value: verification ? verification.label : "", present: Boolean(verification), tone: verification ? verification.tone : "" },
      { key: "review_findings", label: "审查问题", value: review.map((item) => item.title).join("；"), present: review.length > 0 }
    ];
    return {
      id: text(object.scene_object_id),
      component_id: text(display.component_id) || text(object.scene_object_id),
      title: titleOf(object),
      family: family,
      family_label: familyLabel(object),
      color: familyInfo(family).color,
      lead: isLead(object),
      indicative: indicative,
      group: group.id,
      group_label: group.label,
      parts: parts,
      fields: fields,
      relations: relations,
      source: source,
      verification: verification,
      review_findings: review,
      assembly_issues: assembly,
      status: {
        status: text(object.status), geometry: text(object.geometry_status), vertical: text(object.z_status),
        identity: text(object.identity_status), render_mode: text(object.render_mode),
        missing_fields: ((object && object.missing_fields) || []).map(String)
      }
    };
  }

  // How much of the owner's field list the card carries for this object.
  function cardCompleteness(model) {
    const byKey = {};
    model.fields.forEach((field) => { byKey[field.key] = field; });
    const present = CARD_FIELDS.filter((key) => byKey[key] && byKey[key].present);
    return {
      fields: CARD_FIELDS.length,
      present: present.length,
      ratio: present.length / CARD_FIELDS.length,
      missing: CARD_FIELDS.filter((key) => present.indexOf(key) < 0)
    };
  }

  function searchText(object) {
    const display = (object && object.display) || {};
    return [
      object && object.scene_object_id, object && object.solid_id, display.mark, display.label,
      display.component_id, display.type_id, familyLabel(object),
      groupInfo(groupOf(object)).label, indicativeOf(object) ? INDICATIVE_TAG : ""
    ].concat((object && object.building_object_ids) || [], (object && object.candidate_group_ids) || [])
      .map(text).filter(Boolean).join("\n").toLowerCase();
  }

  function matchesSearch(object, query) {
    const needle = text(query).toLowerCase();
    if (!needle) return true;
    return searchText(object).indexOf(needle) >= 0;
  }

  return Object.freeze({
    CARD_FIELDS,
    FAMILIES,
    GROUPS,
    INDICATIVE_TAG,
    PART_ROLES,
    RELATION_LABELS,
    SEVERITIES,
    SEVERITY_INFO,
    VERIFICATION,
    anchorOf,
    cardCompleteness,
    cardModel,
    evidenceJump,
    familyInfo,
    familyLabel,
    familyOf,
    findingEvidence,
    findingsOf,
    formatElevation,
    groupInfo,
    groupOf,
    hexToRgb,
    highestSeverity,
    indexFindings,
    indicativeOf,
    isLead,
    materialOf,
    partsOf,
    matchesSearch,
    normalizeFinding,
    normalizeSeverity,
    relationsOf,
    searchText,
    sectionOf,
    severityInfo,
    sourceJump,
    sourceKey,
    sourceKeys,
    sourceOf,
    titleOf,
    verificationOf,
    verticalEnd
  });
});
