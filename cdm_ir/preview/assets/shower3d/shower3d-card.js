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

  // Family → label, colour (sRGB) and the layer toggle it belongs to. Order is the legend order.
  const FAMILIES = [
    { id: "column", label: "柱", color: "#e3a857", layer: "columns" },
    { id: "beam", label: "梁", color: "#5aa9e6", layer: "beams" },
    { id: "slab", label: "板", color: "#b9c6d3", layer: "slabs" },
    { id: "wall", label: "墙", color: "#86c79a", layer: "walls" },
    { id: "wall_column", label: "墙柱", color: "#d7829b", layer: "columns" },
    { id: "wall_beam", label: "墙梁", color: "#6fd0c5", layer: "beams" },
    { id: "raft", label: "筏板", color: "#9a846c", layer: "slabs" },
    { id: "footing", label: "独立基础", color: "#b3946a", layer: "other" },
    { id: "sump", label: "集水坑", color: "#6f8fc4", layer: "other" },
    { id: "foundation_beam", label: "基础梁", color: "#4f82b8", layer: "beams" },
    { id: "stair", label: "楼梯", color: "#b99cf0", layer: "other" },
    { id: "post_pour_strip", label: "后浇带", color: "#f0d264", layer: "other" },
    { id: "opening", label: "洞口", color: "#57dfcf", layer: "openings" },
    { id: "other", label: "其他", color: "#9aa7b8", layer: "other" }
  ];
  const FAMILY_BY_ID = {};
  FAMILIES.forEach((family) => { FAMILY_BY_ID[family.id] = family; });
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

  // Section text from the type card (`display.section`), else from the instance parameters, else
  // read off the drawn geometry (flagged as such).
  function sectionOf(object) {
    const display = (object && object.display) || {};
    const fromDict = (section) => {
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
      if (!parts.length) {
        Object.keys(section).forEach((key) => {
          const value = section[key];
          if (value == null || isPlainObject(value) || Array.isArray(value)) return;
          parts.push(key + "=" + value);
        });
      }
      return parts.join("，");
    };
    const stated = fromDict(display.section) || fromDict(display.params && display.params.section) || fromDict(display.params);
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
    if ((family === "slab" || family === "raft") && finite(object.z_top_m) && finite(object.z_bottom_m)) {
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
      else if (finite(end.drawn_to_m)) parts.push("未解，画到 " + formatElevation(end.drawn_to_m) + " m");
      else if (finite(drawn)) parts.push("未解，画到 " + formatElevation(drawn) + " m");
      const status = text(end.status);
      const unresolved = !finite(end.value_m) || /unresolved|assumed|bound/i.test(status);
      return { value: parts.join(" = ") || "", status: status, note: text(end.note) || text(end.basis), unresolved: unresolved };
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
    const keys = [];
    source.drawings.forEach((drawing) => {
      source.handles.forEach((handle) => keys.push(sourceKey(drawing.drawing_id, handle)));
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
    const material = isPlainObject(display.material)
      ? Object.keys(display.material).map((key) => display.material[key]).filter((value) => value != null && !isPlainObject(value)).join(" ")
      : text(display.material);
    const height = finite(object.z_top_m) && finite(object.z_bottom_m) ? object.z_top_m - object.z_bottom_m : null;
    const fields = [
      { key: "family", label: "类别", value: familyLabel(object), present: true },
      { key: "mark", label: "编号", value: mark, present: Boolean(mark) },
      { key: "type_id", label: "类型", value: text(display.type_id), present: Boolean(text(display.type_id)), optional: true },
      { key: "section", label: "截面", value: section.value, present: Boolean(section.value), derived: section.derived },
      { key: "material", label: "材料", value: material, present: Boolean(material), optional: true },
      { key: "bottom", label: "底标高", value: bottom.value, present: Boolean(bottom.value), warn: bottom.unresolved, note: bottom.note },
      { key: "top", label: "顶标高", value: top.value, present: Boolean(top.value), warn: top.unresolved, note: top.note },
      { key: "height", label: family === "slab" || family === "raft" ? "厚度" : "高度", value: finite(height) ? (Math.round(height * 1000) / 1000) + " m" : "", present: finite(height), optional: true },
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
      display.component_id, display.type_id, familyLabel(object)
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
    RELATION_LABELS,
    VERIFICATION,
    anchorOf,
    cardCompleteness,
    cardModel,
    familyInfo,
    familyLabel,
    familyOf,
    findingEvidence,
    findingsOf,
    formatElevation,
    hexToRgb,
    indexFindings,
    isLead,
    matchesSearch,
    normalizeFinding,
    relationsOf,
    searchText,
    sectionOf,
    sourceJump,
    sourceKey,
    sourceKeys,
    sourceOf,
    titleOf,
    verificationOf,
    verticalEnd
  });
});
