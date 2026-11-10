export type HitKind = "stroke" | "fill" | "text" | "dimension";

export type HitEntity = {
  object_id: string;
  handle: string | null;
  instance_id: string | null;
  dxf: string | null;
  kind: HitKind | string;
  bbox: [number, number, number, number];
  label?: string | null;
};

export type HitIndexDocument = {
  schema_version: string;
  project_id: string;
  drawing_id: string;
  kind: string;
  region_id: string | null;
  dpi: number;
  source: string;
  cache_key: string;
  view_xyxy: [number, number, number, number];
  pixel_size: [number, number];
  y_axis: "up" | string;
  coordinate_frame: "world" | string;
  pick_pad_world: number;
  alignment: "render_view" | "unavailable" | string;
  entities: HitEntity[];
};

/**
 * How flat a box has to be before it ranks as a line rather than a shape.
 * Nothing a drawing means to express is this thin: the narrowest real strip on
 * these sheets, a hatch rule, is a few thousandths of its own length.
 */
const LINE_FLATNESS = 1e-9;

/**
 * Whether this box is a line, allowing for float noise in a straight one.
 *
 * queryPoint sorts on area before distance, so a line whose bbox is not exactly
 * degenerate loses to any perfectly aligned neighbour inside the pick pad,
 * however far away that neighbour is. Axis 9 of sheet 25D9A is drawn 7e-12
 * world units off vertical — a picometre, and nearer to rounding in the parse
 * than to a width anyone drew — and that was enough to hand 151 of 201 clicks
 * along it to eleven other lines.
 *
 * Exported because a caller that decides for itself whether a hit was a line
 * has to decide it the same way, or it disagrees with the pick it is reading.
 */
export function isLineBox(box: readonly [number, number, number, number]): boolean {
  const width = Math.max(0, box[2] - box[0]);
  const height = Math.max(0, box[3] - box[1]);
  return Math.min(width, height) <= Math.max(width, height) * LINE_FLATNESS;
}

/** The area to rank a box by, with every line ranking alike at zero. */
function bboxArea(box: [number, number, number, number]): number {
  if (isLineBox(box)) return 0;
  return Math.max(0, box[2] - box[0]) * Math.max(0, box[3] - box[1]);
}

/** 0 when the point is inside the box; otherwise distance to its nearest edge. */
function bboxDistance(
  box: [number, number, number, number],
  x: number,
  y: number,
): number {
  const dx = Math.max(box[0] - x, 0, x - box[2]);
  const dy = Math.max(box[1] - y, 0, y - box[3]);
  return Math.hypot(dx, dy);
}

function pointHits(
  box: [number, number, number, number],
  x: number,
  y: number,
  pad: number,
): boolean {
  return x >= box[0] - pad && x <= box[2] + pad && y >= box[1] - pad && y <= box[3] + pad;
}

export function isHitIndexReady(index: HitIndexDocument | null | undefined): index is HitIndexDocument {
  return Boolean(index && index.alignment === "render_view" && Array.isArray(index.entities));
}

export function pixelSizeEquals(
  a: readonly [number, number] | null | undefined,
  b: readonly [number, number] | null | undefined,
): boolean {
  return Boolean(a && b && a[0] > 0 && a[1] > 0 && a[0] === b[0] && a[1] === b[1]);
}

export function hitIndexAlignedWithRender(
  index: HitIndexDocument | null | undefined,
  render: { pixel_size: [number, number] } | null | undefined,
  natural?: { w: number; h: number } | null,
): boolean {
  if (!isHitIndexReady(index)) return false;
  if (render?.pixel_size && !pixelSizeEquals(index.pixel_size, render.pixel_size)) return false;
  if (natural && natural.w > 0 && natural.h > 0) {
    if (index.pixel_size[0] !== natural.w || index.pixel_size[1] !== natural.h) return false;
  }
  return true;
}

/** Minimum on-screen half-width of the clickable strip, in CSS pixels. */
export const PICK_PX = 6;

/**
 * Zoom level past which the pad stops growing. Zero-area entities always
 * outrank non-zero-area ones in the area-first sort, so every world unit the
 * pad gains also lets a line poach clicks aimed at text, dimensions and fills
 * nearby. Measurement on B02: at zoom 0.1 the wider strip recovers 11% of line
 * clicks but steals 20.8% of entity clicks — the trade turns negative around
 * here, so the pad is frozen at its 0.2 width for anything further out.
 */
export const PICK_PAD_MIN_ZOOM = 0.2;

/**
 * World-unit pick pad for the current zoom. The sidecar's fixed
 * pick_pad_world is the floor; once the view is zoomed out far enough that
 * the floor would render thinner than `pickPx` screen pixels, the pad grows
 * so hairline entities (axis lines) stay clickable. Zooming in never shrinks
 * the pad below the sidecar value — inside the wide strip the distance
 * tie-break in queryPoint picks the line actually under the cursor.
 */
export function pickPadWorldForZoom(
  index: HitIndexDocument,
  zoom: number,
  pickPx: number = PICK_PX,
): number {
  const base = Number(index.pick_pad_world) || 0;
  const requestedZoom = Number(zoom) > 0 ? Number(zoom) : 1;
  const effectiveZoom = Math.max(requestedZoom, PICK_PAD_MIN_ZOOM);
  const [xmin, ymin, xmax, ymax] = index.view_xyxy ?? [0, 0, 0, 0];
  const [width, height] = index.pixel_size ?? [0, 0];
  // Renders are uniform-scale; max() keeps ≥ pickPx on both axes regardless.
  const worldPerPng = Math.max(
    width > 0 ? Math.abs(xmax - xmin) / width : 0,
    height > 0 ? Math.abs(ymax - ymin) / height : 0,
  );
  if (!(worldPerPng > 0)) return base;
  return Math.max(base, (pickPx * worldPerPng) / effectiveZoom);
}

export function queryPoint(
  index: HitIndexDocument,
  worldX: number,
  worldY: number,
  padWorld?: number,
): HitEntity | null {
  const pad = padWorld ?? (Number(index.pick_pad_world) || 0);
  let best: HitEntity | null = null;
  let bestArea = Number.POSITIVE_INFINITY;
  let bestDist = Number.POSITIVE_INFINITY;
  let bestId = "";
  for (const entity of index.entities) {
    if (!entity?.bbox || entity.bbox.length !== 4) continue;
    if (!pointHits(entity.bbox, worldX, worldY, pad)) continue;
    const area = bboxArea(entity.bbox);
    // Axis lines are degenerate boxes (area 0), and the pick pad is wide
    // enough to sweep in several parallel lines at once. Distance breaks that
    // tie toward the line actually under the cursor; the object_id ordering
    // only decides genuinely coincident geometry (e.g. a crossing).
    const dist = bboxDistance(entity.bbox, worldX, worldY);
    const id = entity.object_id;
    if (
      area < bestArea ||
      (area === bestArea && dist < bestDist) ||
      (area === bestArea && dist === bestDist && id < bestId)
    ) {
      best = entity;
      bestArea = area;
      bestDist = dist;
      bestId = id;
    }
  }
  return best;
}
