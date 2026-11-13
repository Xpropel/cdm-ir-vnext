// 3D_Shower staging: what the showcase features need that can be worked out without a browser.
//   - storey levels: the elevation range and the display name of every storey of the switcher;
//   - the axis grid, from the grid anchors the scene's members already carry;
//   - which storey a drawing belongs to, from the source drawings of the members;
//   - the construction sequence of the growth animation (foundation, then storey by storey the
//     columns and walls, the beams, the slabs);
//   - the timeline of the guided tour.
// Everything here is derived from fields the scene has; what the scene does not say stays unsaid.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  root.CDMIR3DStage = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const FOUNDATION_FAMILIES = { raft: 0, footing: 1, foundation_beam: 2, sump: 3 };
  const VERTICAL_FAMILIES = { column: true, wall: true, wall_column: true };
  const PHASES = ["foundation", "vertical", "beam", "slab", "stair"];
  const PHASE_LABELS = { foundation: "基础", vertical: "柱墙", beam: "梁", slab: "板", stair: "楼梯" };

  function finite(value) {
    return typeof value === "number" && Number.isFinite(value);
  }

  function formatLevel(value) {
    if (!finite(value)) return "";
    const text = Math.abs(value).toFixed(3);
    return (value < 0 && Number(text) !== 0 ? "-" : "") + text;
  }

  // The elevation a storey id carries: "storey:el-3.100" → -3.1, "band:7.75" → 7.75.
  function storeyElevation(id) {
    const text = String(id == null ? "" : id);
    const match = /(?:^|:)el(-?\d+(?:\.\d+)?)$/.exec(text) || /^band:(-?\d+(?:\.\d+)?)$/.exec(text);
    if (!match) return null;
    const value = Number(match[1]);
    return Number.isFinite(value) ? value : null;
  }

  // Storeys of the switcher, lowest first: [{id, index, low_m, high_m, name, short, foundation}].
  // `storeys` is the viewer's storey model ([{id, label, low?, high?}]); `index` is the position
  // in that list. The scene names a storey by the elevation it starts at; the range runs to the
  // next storey's start (the topmost one is open-ended). `members` ([{storeys: [id], family,
  // top_m}]), when given, close the topmost range at the highest member and mark the storey that
  // holds the foundation.
  function storeyLevels(storeys, members) {
    const list = (storeys || []).map((storey, index) => {
      let low = storeyElevation(storey.id);
      // elevation bands of a scene without storey refs are named by their upper bound
      if (String(storey.id).indexOf("band:") === 0) low = finite(storey.low) && storey.low > -Infinity ? storey.low : null;
      return { id: storey.id, index: index, label: storey.label, low_m: low, high_m: null, band_high: finite(storey.high) && storey.high < Infinity ? storey.high : null };
    });
    const known = list.filter((item) => item.low_m != null).sort((a, b) => a.low_m - b.low_m);
    const unknown = list.filter((item) => item.low_m == null);
    known.forEach((item, at) => { item.high_m = at + 1 < known.length ? known[at + 1].low_m : item.band_high; });
    unknown.forEach((item) => { item.high_m = item.band_high; });
    const tops = new Map();
    const foundation = new Set();
    (members || []).forEach((member) => {
      (member.storeys || []).forEach((id) => {
        if (finite(member.top_m) && (!tops.has(id) || member.top_m > tops.get(id))) tops.set(id, member.top_m);
        if (Object.prototype.hasOwnProperty.call(FOUNDATION_FAMILIES, member.family)) foundation.add(id);
      });
    });
    return unknown.concat(known).map((item) => {
      const open = item.high_m == null;
      let name;
      if (item.low_m == null && item.high_m == null) name = String(item.label || item.id).replace(/^storey:/, "");
      else if (item.low_m == null) name = formatLevel(item.high_m) + " 以下";
      else if (open) name = formatLevel(item.low_m) + " 以上";
      else name = formatLevel(item.low_m) + "～" + formatLevel(item.high_m);
      return {
        id: item.id,
        index: item.index,
        low_m: item.low_m,
        high_m: item.high_m,
        top_m: tops.has(item.id) ? tops.get(item.id) : null,
        name: name,
        short: item.low_m != null ? formatLevel(item.low_m) : name,
        foundation: foundation.has(item.id)
      };
    });
  }

  // ---------------------------------------------------------------- axis grid

  function median(values) {
    const sorted = values.slice().sort((a, b) => a - b);
    return sorted[Math.floor(sorted.length / 2)];
  }

  // "3+110/E-50" → {x: "3", dx: 110, y: "E", dy: -50} (offsets in mm); null for anything else,
  // such as the "@3600" anchors of a frame without numbered axes.
  function parseAnchor(text) {
    const match = /^([0-9A-Za-z]+(?:\/[0-9A-Za-z]+)?)([+-]\d+(?:\.\d+)?)?\/([0-9A-Za-z]+)([+-]\d+(?:\.\d+)?)?$/.exec(String(text || "").trim());
    if (!match) return null;
    return { x: match[1], dx: Number(match[2] || 0), y: match[3], dy: Number(match[4] || 0) };
  }

  // The axis grid the members stand on: {x: [{label, at_m, members}], y: [...], frame}.
  // A column carries the grid intersection it was drawn at and its offset from it
  // (display.params.drawn_grid + drawn_grid_offset_mm, or display.anchor "3+110/E-50") next to
  // its position in the unified frame; the axis is where position minus offset gathers. Members
  // of a detached frame (drawn shifted for display only) are left out. Axes the members do not
  // name are not invented.
  function gridAxes(objects) {
    const xs = new Map();
    const ys = new Map();
    const frames = new Map();
    (objects || []).forEach((object) => {
      const geometry = (object && object.geometry) || {};
      const frame = String(geometry.frame_id || "");
      frames.set(frame, (frames.get(frame) || 0) + 1);
    });
    let mainFrame = "";
    let most = -1;
    frames.forEach((count, frame) => { if (count > most) { most = count; mainFrame = frame; } });
    (objects || []).forEach((object) => {
      const geometry = (object && object.geometry) || {};
      const display = (object && object.display) || {};
      const origin = geometry.origin;
      if (!Array.isArray(origin) || !finite(origin[0]) || !finite(origin[1])) return;
      if (String(geometry.frame_id || "") !== mainFrame || geometry.display_offset_m || display.placement) return;
      const params = display.params || {};
      let anchor = null;
      if (typeof params.drawn_grid === "string" && params.drawn_grid.indexOf("/") > 0) {
        const parts = params.drawn_grid.split("/");
        const offset = Array.isArray(params.drawn_grid_offset_mm) ? params.drawn_grid_offset_mm : [0, 0];
        anchor = { x: parts.slice(0, -1).join("/"), y: parts[parts.length - 1], dx: Number(offset[0]) || 0, dy: Number(offset[1]) || 0 };
      } else {
        anchor = parseAnchor(display.anchor);
      }
      if (!anchor || !anchor.x || !anchor.y) return;
      if (!xs.has(anchor.x)) xs.set(anchor.x, []);
      if (!ys.has(anchor.y)) ys.set(anchor.y, []);
      xs.get(anchor.x).push(origin[0] - anchor.dx / 1000);
      ys.get(anchor.y).push(origin[1] - anchor.dy / 1000);
    });
    const axes = (map) => [...map.entries()]
      .map((entry) => ({ label: entry[0], at_m: Math.round(median(entry[1]) * 1000) / 1000, members: entry[1].length }))
      .sort((a, b) => a.at_m - b.at_m);
    return { x: axes(xs), y: axes(ys), frame: mainFrame, basis: "column_grid_anchor" };
  }

  // ---------------------------------------------------------------- drawing → storey

  // The storey a drawing shows, from the members read from it: the storey that holds the most
  // of them (the lowest one on a tie). null when fewer than `least` members cite the drawing.
  // members: [{storeys: [id], drawings: [drawing_id]}]; order: storey ids, lowest first.
  function storeyOfDrawing(members, drawingId, order, least) {
    const wanted = String(drawingId || "");
    if (!wanted) return null;
    const counts = new Map();
    let cited = 0;
    (members || []).forEach((member) => {
      if (!(member.drawings || []).some((id) => String(id) === wanted)) return;
      cited += 1;
      (member.storeys || []).forEach((id) => counts.set(id, (counts.get(id) || 0) + 1));
    });
    if (cited < (least == null ? 3 : least) || !counts.size) return null;
    const rank = new Map((order || []).map((id, index) => [id, index]));
    let best = null;
    counts.forEach((count, id) => {
      const position = rank.has(id) ? rank.get(id) : 1e6;
      if (!best || count > best.count || (count === best.count && position < best.position)) best = { storey: id, count: count, position: position };
    });
    return { storey: best.storey, count: best.count, cited: cited, share: best.count / cited };
  }

  // ---------------------------------------------------------------- construction sequence

  function phaseOf(family, group) {
    if (Object.prototype.hasOwnProperty.call(FOUNDATION_FAMILIES, family) || group === "foundation") return "foundation";
    if (VERTICAL_FAMILIES[family]) return "vertical";
    if (family === "beam" || family === "wall_beam") return "beam";
    if (family === "stair") return "stair";
    return "slab";
  }

  // Index of the floor level a member is built with. A column or wall is cast up to the first
  // floor above its foot; a beam, a slab or a stair flight belongs to the floor its top is at.
  function levelIndex(levels, phase, z0, z1) {
    if (!levels.length) return 0;
    if (phase === "vertical") {
      for (let index = 0; index < levels.length; index += 1) if (levels[index] > z0 + 0.3) return index;
      return levels.length - 1;
    }
    let best = 0;
    let gap = Infinity;
    for (let index = 0; index < levels.length; index += 1) {
      const distance = Math.abs(levels[index] - z1);
      if (distance < gap) { gap = distance; best = index; }
    }
    return best;
  }

  // When each member appears in the growth animation.
  //   items:  [{family, group, z0, z1, x, y}] (elevations and plan centre in metres; an item
  //           without elevations never appears on its own and gets the time 0)
  //   levels: floor elevations, lowest first
  // Returns {at: Float32Array (0..1 per item), stages: [{phase, label, level_m, t0, t1, count}]}:
  // the foundation first, then floor by floor the columns and walls that reach it, its beams,
  // its slabs, its stairs. Inside a stage the members follow each other across the plan.
  function constructionSequence(items, levels) {
    const floors = (levels || []).filter(finite).slice().sort((a, b) => a - b);
    const count = items.length;
    const at = new Float32Array(count);
    const groups = new Map();
    for (let index = 0; index < count; index += 1) {
      const item = items[index];
      if (!finite(item.z0) || !finite(item.z1)) continue;
      const phase = phaseOf(item.family, item.group);
      const level = phase === "foundation" ? -1 : levelIndex(floors, phase, item.z0, item.z1);
      const key = (level + 1) * PHASES.length + PHASES.indexOf(phase);
      if (!groups.has(key)) groups.set(key, { key: key, phase: phase, level: level, members: [] });
      groups.get(key).members.push(index);
    }
    const ordered = [...groups.values()].sort((a, b) => a.key - b.key);
    // A stage lasts longer the more members it has, but far from in proportion: a floor of three
    // hundred slabs must not take a hundred times as long as the raft.
    let total = 0;
    ordered.forEach((group) => { group.weight = 1 + Math.sqrt(group.members.length) / 3; total += group.weight; });
    let clock = 0;
    const stages = ordered.map((group) => {
      const t0 = clock / total;
      clock += group.weight;
      const t1 = clock / total;
      const sweep = (index) => {
        const item = items[index];
        if (group.phase === "foundation") return (FOUNDATION_FAMILIES[item.family] || 0) * 1e6 + item.z0 * 1e3 + (item.x || 0);
        return (item.x || 0) + (item.y || 0) * 0.35;
      };
      group.members.sort((a, b) => sweep(a) - sweep(b) || a - b);
      const span = (t1 - t0) * 0.82;
      group.members.forEach((index, order) => { at[index] = t0 + span * (group.members.length > 1 ? order / (group.members.length - 1) : 0); });
      const level = group.level >= 0 && group.level < floors.length ? floors[group.level] : null;
      return {
        phase: group.phase,
        label: group.phase === "foundation" ? PHASE_LABELS.foundation
          : level == null ? PHASE_LABELS[group.phase]
            : group.phase === "vertical" ? PHASE_LABELS.vertical + " · 至 " + formatLevel(level) : PHASE_LABELS[group.phase] + " · " + formatLevel(level),
        level_m: level,
        t0: t0,
        t1: t1,
        count: group.members.length
      };
    });
    return { at: at, stages: stages };
  }

  // The stage running at time t (0..1) of a sequence, or null before the first one.
  function stageAt(stages, t) {
    let current = null;
    for (let index = 0; index < (stages || []).length; index += 1) {
      if (stages[index].t0 <= t) current = stages[index];
      else break;
    }
    return current;
  }

  // ---------------------------------------------------------------- guided tour

  // Segments of the guided tour on one clock (seconds): grow, orbit, explode, fly to the member
  // with the review finding, hold. `options` overrides the lengths; a length of 0 drops a segment.
  function tourPlan(options) {
    const lengths = Object.assign({ grow: 14, orbit: 9, explode: 5, fly: 2.4, hold: 5 }, options || {});
    const plan = [];
    let clock = 0;
    ["grow", "orbit", "explode", "fly", "hold"].forEach((id) => {
      const length = Number(lengths[id]);
      if (!(length > 0)) return;
      plan.push({ id: id, t0: clock, t1: clock + length });
      clock += length;
    });
    return { segments: plan, duration: clock };
  }

  // Where the tour is at time t: {id, index, k} with k the progress 0..1 inside the segment.
  function tourAt(plan, t) {
    const segments = plan.segments;
    if (!segments.length) return null;
    const time = Math.max(0, Math.min(plan.duration, t));
    for (let index = 0; index < segments.length; index += 1) {
      const segment = segments[index];
      if (time < segment.t1 || index === segments.length - 1) {
        return { id: segment.id, index: index, k: Math.max(0, Math.min(1, (time - segment.t0) / (segment.t1 - segment.t0))) };
      }
    }
    return null;
  }

  function smooth(k) {
    const t = Math.max(0, Math.min(1, k));
    return t * t * (3 - 2 * t);
  }

  return Object.freeze({
    PHASE_LABELS,
    constructionSequence,
    formatLevel,
    gridAxes,
    parseAnchor,
    phaseOf,
    smooth,
    stageAt,
    storeyElevation,
    storeyLevels,
    storeyOfDrawing,
    tourAt,
    tourPlan
  });
});
