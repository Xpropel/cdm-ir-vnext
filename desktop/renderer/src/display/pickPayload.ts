import type { UiActiveObject } from "../api/bridge";
import type { HitEntity } from "./hitQuery.ts";

export type PickOrigin = {
  drawing_id: string;
  region_id?: string | null;
  /**
   * The click in world coordinates, or null when nothing was clicked (a plan
   * finding highlighting an entity it matched by label, say). Never synthesise
   * one from the bbox: the backend already falls back to the bbox centre, and
   * a fabricated point would be indistinguishable from a real click.
   */
  point: [number, number] | null;
  kind?: UiActiveObject["kind"];
  label?: string | null;
};

/**
 * Builds the ui/state pick payload from the entity the hit index returned.
 *
 * Split out of the click handler so the field list is testable: the click
 * point was computed and then dropped here for the whole life of the axis-pick
 * bug, and nothing outside a running renderer could see that.
 */
export function activeObjectFromHit(hit: HitEntity, origin: PickOrigin): UiActiveObject {
  return {
    object_id: hit.object_id,
    object_namespace: "cad_entity",
    drawing_id: origin.drawing_id,
    region_id: origin.region_id ?? null,
    handle: hit.handle,
    instance_id: hit.instance_id,
    dxf: hit.dxf,
    kind: (hit.kind as UiActiveObject["kind"]) ?? origin.kind ?? "stroke",
    bbox: hit.bbox,
    point: origin.point,
    label: origin.label !== undefined ? origin.label : hit.label ?? null,
    fact_ref: null,
  };
}

export function formatPickPayload(active: UiActiveObject | null | undefined): string {
  if (!active) return "未点选图元";
  const handle = String(active.handle || "").trim() || "无 handle";
  const drawing = String(active.drawing_id || "").trim() || "无 drawing_id";
  const kind = String(active.kind || "cad");
  const label = String(active.label || "").trim();
  const bbox = Array.isArray(active.bbox) && active.bbox.length === 4
    ? `bbox ${active.bbox.map((value) => Math.round(Number(value))).join(",")}`
    : "无 bbox";
  const parts = [`点选 ${handle}`, drawing, kind, bbox];
  if (label) parts.push(label);
  return parts.join(" · ");
}

/**
 * The pick chip is on-screen only, so a question like 「这个对象的参数」 reaches the
 * model with nothing to resolve. Restate the chip in the turn when the wording
 * points at the selection; unrelated turns stay untouched so plan routing keeps
 * owning them.
 *
 * Mirrors PICK_REFERENCE_RE in cdm_ir/vnext/desktop_bridge/pick_context.py --
 * keep the two spellings identical, or a turn gets restated on one side and
 * not the other. The plural terms are for a dragged box, which only the
 * backend restates; they belong here too so both sides agree on which turns
 * point at the selection.
 */
const PICK_REFERENCE_RE =
  /这个|这条|这根|这块|这道|该对象|该图元|该构件|选中|选的|刚点|当前对象|此对象|这些|这几|这一片|这片|框选|圈中/;

export function pickContextLine(
  text: string,
  active: UiActiveObject | null | undefined,
): string {
  if (!active) return "";
  // A turn that already carries a context line must not gain a second one.
  // The backend yields when it sees these markers, so this is the only guard
  // against a resend path stacking prefixes. 当前框选 is in the list even though
  // only the backend writes it: a pick line stacked on a box line would claim
  // both at once, and the snapshot cannot hold both (display.py:413).
  if (
    text.includes("当前点选")
    || text.includes("当前未选中任何对象")
    || text.includes("当前框选")
  ) return "";
  // 「这个方案里…」 is a plan question wearing a demonstrative; leave plan routing alone.
  if (text.includes("方案")) return "";
  if (!PICK_REFERENCE_RE.test(text)) return "";
  // Label every field and keep the bbox unrounded: resolve returns the wrong
  // axis when it gets a bare bbox without the handle.
  const fields: string[] = [];
  const handle = String(active.handle || "").trim();
  const drawing = String(active.drawing_id || "").trim();
  const label = String(active.label || "").trim();
  const scene = String(active.scene_object_id || "").trim();
  const building = (active.building_object_ids || []).filter(Boolean);
  if (handle) fields.push(`handle=${handle}`);
  if (drawing) fields.push(`drawing_id=${drawing}`);
  if (active.kind) fields.push(`kind=${String(active.kind)}`);
  if (label) fields.push(`label=${label}`);
  if (scene) fields.push(`scene_object_id=${scene}`);
  if (building.length) fields.push(`building_object_id=${building[0]}`);
  if (Array.isArray(active.bbox) && active.bbox.length === 4) {
    fields.push(`bbox=${active.bbox.join(",")}`);
  }
  // After the bbox, matching pick_context.py: the model may hand either side's
  // line back, so the field order has to be the same in both. An axis line's
  // bbox names the whole run, and without the click the line cannot say which
  // of its intersections was meant.
  if (Array.isArray(active.point) && active.point.length === 2) {
    fields.push(`point=${active.point.join(",")}`);
  }
  if (!fields.length) return "";
  return `（当前点选 ${fields.join(" ")}）`;
}

export function withPickContext(
  text: string,
  active: UiActiveObject | null | undefined,
): string {
  const line = pickContextLine(text, active);
  return line ? `${line}\n${text}` : text;
}
