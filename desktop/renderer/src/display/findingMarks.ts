import type {
  DisplayCommand,
  FindingSeverity,
  ReviewFindingItem,
  RevealOverlayMode,
  WorldBox,
} from "../api/bridge";
import type { FocusFrame } from "./coords";

export const SEVERITIES: readonly FindingSeverity[] = ["critical", "high", "medium", "low"];

export const SEVERITY_LABELS: Readonly<Record<FindingSeverity, string>> = {
  critical: "严重",
  high: "高",
  medium: "中",
  low: "低",
};

export const CATEGORY_LABELS: Readonly<Record<string, string>> = {
  drawing_conflict: "与图纸冲突",
  missing_in_plan: "图纸要求方案未写",
  scope_mismatch: "适用范围不符",
  plan_internal: "方案内部矛盾",
  needs_confirmation: "证据不足，需人工确认",
};

export const LABEL_MAX = 16;
export const SHOWN_IDS_MAX = 50;

export const FOCUS_MARGIN_RATIO = 0.4;
export const FOCUS_MIN_SIDE_RATIO = 0.18;
export const CHIP_MAX_WIDTH = 220;

type BoxLike = readonly [number, number, number, number];

/** A server-named component ("柱 KZ-1") and how many cited refs carry that name. */
export type ComponentCount = { label: string; count: number };

export type FindingEvidence = {
  drawing_id: string;
  drawing_title: string | null;
  /** Formal sheet number ("06/33") when the payload carries one. */
  drawing_number: string | null;
  handles: string[];
  note: string | null;
  boxes: WorldBox[];
  components: ComponentCount[];
};

/**
 * A model recognition the finding's cited handles belong to: `verified` when code
 * checked it against the drawing, otherwise a clue to confirm by hand.
 */
export type FindingBasis = {
  verified: boolean;
  label: string;
  category: string | null;
  mark: string | null;
  drawing_id: string | null;
};

export const BASIS_LABELS = { verified: "模型识别·已核对", clue: "模型识别·待核对" } as const;

export const BASIS_MEMBER_LABELS: Readonly<Record<string, string>> = {
  wall: "墙身",
  wall_column: "墙柱",
  wall_beam: "墙梁",
};

/** One finding as drawn on one drawing; `boxes` only ever holds that drawing's boxes. */
export type FindingMark = {
  finding_id: string;
  drawing_id: string;
  severity: FindingSeverity;
  category: string;
  label: string;
  title: string;
  reason: string | null;
  suggestion: string | null;
  plan_quote: string | null;
  plan_section: string | null;
  plan_title: string | null;
  inbox_entry_id: string | null;
  recorded_at: string | null;
  boxes: WorldBox[];
  evidence: FindingEvidence[];
  assist_basis: FindingBasis[];
  revealed: boolean;
};

export type RevealedEntry = {
  request_id: string | null;
  drawing_id: string;
  items: FindingMark[];
  focus_finding_id: string | null;
};

export type NormalizedReveal = {
  request_id: string;
  project_id: string | null;
  drawing_id: string;
  region_id: string | null;
  render_kind: "sheet" | "working_set";
  overlay_mode: RevealOverlayMode;
  items: FindingMark[];
  focus_finding_id: string | null;
  focus_bbox: WorldBox | null;
  resolved_title: string | null;
  drawing_number: string | null;
};

export type FindingGroup = {
  drawing_id: string;
  drawing_title: string | null;
  drawing_number: string | null;
  marks: FindingMark[];
};

function text(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed || null;
}

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function own<T>(table: Readonly<Record<string, T>>, key: string): T | undefined {
  return Object.hasOwn(table, key) ? table[key] : undefined;
}

export function normalizeSeverity(value: unknown): FindingSeverity {
  const folded = String(value ?? "").trim().toLowerCase();
  return (SEVERITIES as readonly string[]).includes(folded) ? (folded as FindingSeverity) : "medium";
}

/** critical 3, high 2, medium 1, low 0; unknown values rank as medium. */
export function severityRank(value: unknown): number {
  return SEVERITIES.length - 1 - SEVERITIES.indexOf(normalizeSeverity(value));
}

export function severityLabel(value: unknown): string {
  return SEVERITY_LABELS[normalizeSeverity(value)];
}

export function categoryLabel(value: unknown): string {
  const key = String(value ?? "").trim();
  return own(CATEGORY_LABELS, key) ?? (key || "未分类");
}

export function chipText(mark: Pick<FindingMark, "severity" | "label">): string {
  return `${severityLabel(mark.severity)} · ${mark.label}`;
}

/** A sheet number as sheets are cited: "6/33" → "06/33"; any other number verbatim. */
export function formalSheetNumber(value: unknown): string | null {
  const raw = typeof value === "string" ? value.trim() : "";
  const match = /^0*(\d+)\s*\/\s*0*(\d+)$/.exec(raw);
  if (!match) return raw || null;
  const width = Math.max(2, match[2].length);
  return `${match[1].padStart(width, "0")}/${match[2].padStart(width, "0")}`;
}

/** "06/33 水池处筏板基础底板配筋图"; the drawing id stands in until the number is known. */
export function sheetHeading(
  drawingId: string,
  number: string | null | undefined,
  title: string | null | undefined,
): string {
  const head = number?.trim() || drawingId;
  const name = title?.trim();
  return name ? `${head} ${name}` : head;
}

/** Most severe first, then newest, then id: the order lists and ui/state use. */
export function compareMarks(a: FindingMark, b: FindingMark): number {
  return (
    severityRank(b.severity) - severityRank(a.severity)
    || String(b.recorded_at ?? "").localeCompare(String(a.recorded_at ?? ""))
    || a.finding_id.localeCompare(b.finding_id)
  );
}

export function normalizeWorldBox(raw: unknown): WorldBox | null {
  if (!Array.isArray(raw) || raw.length !== 4) return null;
  const values = raw.map((value) =>
    typeof value === "number" ? value : typeof value === "string" && value.trim() ? Number(value) : Number.NaN,
  );
  if (!values.every((value) => Number.isFinite(value))) return null;
  const [x0, y0, x1, y1] = values;
  return [Math.min(x0, x1), Math.min(y0, y1), Math.max(x0, x1), Math.max(y0, y1)];
}

function normalizeBoxes(raw: unknown): WorldBox[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const boxes: WorldBox[] = [];
  for (const item of raw) {
    const box = normalizeWorldBox(item);
    if (!box) continue;
    const key = box.join(",");
    if (seen.has(key)) continue;
    seen.add(key);
    boxes.push(box);
  }
  return boxes;
}

function normalizeEvidence(raw: unknown): FindingEvidence[] {
  if (!Array.isArray(raw)) return [];
  const evidence: FindingEvidence[] = [];
  for (const item of raw) {
    const row = record(item);
    const drawingId = text(row?.drawing_id);
    if (!row || !drawingId) continue;
    evidence.push({
      drawing_id: drawingId,
      drawing_title: text(row.drawing_title),
      drawing_number: formalSheetNumber(row.drawing_number),
      handles: Array.isArray(row.handles)
        ? row.handles.map((handle) => String(handle ?? "").trim()).filter(Boolean)
        : [],
      note: text(row.note),
      boxes: normalizeBoxes(row.boxes),
      components: componentCounts(row.components),
    });
  }
  return evidence;
}

/**
 * Component names of one evidence item in cited order, repeats folded into a
 * count. Accepts `{ref, label}` rows, plain labels and `{label, count}` rows.
 */
export function componentCounts(raw: unknown): ComponentCount[] {
  if (!Array.isArray(raw)) return [];
  const counts = new Map<string, number>();
  for (const entry of raw) {
    const row = typeof entry === "string" ? { label: entry } : record(entry);
    const label = typeof row?.label === "string" ? row.label.trim() : "";
    if (!label) continue;
    const count = typeof row?.count === "number" && Number.isInteger(row.count) && row.count > 0 ? row.count : 1;
    counts.set(label, (counts.get(label) ?? 0) + count);
  }
  return [...counts].map(([label, count]) => ({ label, count }));
}

/** "梁段 ×12" for a repeated component, the bare label otherwise. */
export function componentText(item: ComponentCount): string {
  return item.count > 1 ? `${item.label} ×${item.count}` : item.label;
}

/** The finding's `assist_basis` rows, verified ones first; anything not "verified" counts as a clue. */
export function normalizeAssistBasis(raw: unknown): FindingBasis[] {
  if (!Array.isArray(raw)) return [];
  const basis: FindingBasis[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    const row = record(item);
    if (!row) continue;
    const verified = text(row.status) === "verified";
    const entry: FindingBasis = {
      verified,
      label: text(row.label) ?? (verified ? BASIS_LABELS.verified : BASIS_LABELS.clue),
      category: text(row.category),
      mark: text(row.mark),
      drawing_id: text(row.drawing_id),
    };
    const key = JSON.stringify(entry);
    if (seen.has(key)) continue;
    seen.add(key);
    basis.push(entry);
  }
  return [...basis.filter((entry) => entry.verified), ...basis.filter((entry) => !entry.verified)];
}

/** The list row's note: whether the model recognitions behind the finding are all verified. */
export function basisSummary(basis: readonly FindingBasis[]): string | null {
  if (!basis.length) return null;
  return basis.every((entry) => entry.verified) ? BASIS_LABELS.verified : "含模型识别线索";
}

/** "墙身 Q-1"; the bare member kind for an unmarked one. */
export function basisMemberText(entry: FindingBasis): string {
  const kind = entry.category ? own(BASIS_MEMBER_LABELS, entry.category) ?? entry.category : "构件";
  return entry.mark ? `${kind} ${entry.mark}` : kind;
}

/**
 * Normalizes one finding for one drawing. Boxes come from that drawing's
 * evidence; the top-level `boxes` is only trusted when the payload was already
 * scoped to the drawing (a reveal command or a per-drawing fetch). Without that
 * scope it can mix several sheets' coordinates.
 */
export function findingMarkFrom(
  raw: ReviewFindingItem | Record<string, unknown> | null | undefined,
  drawingId: string,
  options: { revealed?: boolean; boxesAreForDrawing?: boolean } = {},
): FindingMark | null {
  const row = record(raw);
  const findingId = text(row?.finding_id);
  if (!row || !findingId) return null;
  const anchor = record(row.plan_anchor);
  const title = text(row.title) ?? findingId;
  const label = Array.from(text(row.label) ?? title).slice(0, LABEL_MAX).join("");
  const evidence = normalizeEvidence(row.evidence);
  const onDrawing = normalizeBoxes(
    evidence.filter((item) => item.drawing_id === drawingId).flatMap((item) => item.boxes),
  );
  return {
    finding_id: findingId,
    drawing_id: drawingId,
    severity: normalizeSeverity(row.severity),
    category: text(row.category) ?? "",
    label,
    title,
    reason: text(row.reason),
    suggestion: text(row.suggestion),
    plan_quote: text(row.plan_quote) ?? text(anchor?.quote),
    plan_section: text(row.plan_section) ?? text(anchor?.section),
    plan_title: text(row.plan_title),
    inbox_entry_id: text(row.inbox_entry_id),
    recorded_at: text(row.recorded_at),
    boxes: onDrawing.length ? onDrawing : options.boxesAreForDrawing ? normalizeBoxes(row.boxes) : [],
    evidence,
    assist_basis: normalizeAssistBasis(row.assist_basis),
    revealed: Boolean(options.revealed),
  };
}

function findingRows(result: unknown): Record<string, unknown>[] {
  const top = record(result);
  if (!top) return [];
  const rows = Array.isArray(top.findings)
    ? top.findings
    : Array.isArray(record(top.data)?.findings)
      ? (record(top.data)!.findings as unknown[])
      : [];
  return rows.map(record).filter((row): row is Record<string, unknown> => row !== null);
}

function isWithdrawn(row: Record<string, unknown>): boolean {
  return String(row.status ?? "open").trim().toLowerCase() === "withdrawn";
}

/** GET …/review/findings?drawing_id=D → that drawing's open marks. */
export function normalizeStoredFindings(result: unknown, drawingId: string): FindingMark[] {
  const marks: FindingMark[] = [];
  const seen = new Set<string>();
  for (const row of findingRows(result)) {
    if (isWithdrawn(row)) continue;
    const mark = findingMarkFrom(row, drawingId, { boxesAreForDrawing: true });
    if (!mark || seen.has(mark.finding_id)) continue;
    seen.add(mark.finding_id);
    marks.push(mark);
  }
  return marks;
}

/**
 * GET …/review/findings (no drawing) → one group per evidence drawing, in sheet
 * order. A finding with evidence on two sheets appears in both groups; one with
 * no drawing evidence (plan_internal) lands in `unplaced`.
 */
export function groupFindingsByDrawing(
  result: unknown,
  sheetOrder: readonly string[] = [],
): { groups: FindingGroup[]; unplaced: FindingMark[]; total: number } {
  const groups = new Map<string, FindingGroup>();
  const unplaced: FindingMark[] = [];
  const findingIds = new Set<string>();
  const seen = new Set<string>();
  for (const row of findingRows(result)) {
    if (isWithdrawn(row)) continue;
    const drawingIds = [...new Set(normalizeEvidence(row.evidence).map((item) => item.drawing_id))];
    if (!drawingIds.length) {
      const mark = findingMarkFrom(row, "");
      if (mark && !seen.has(`:${mark.finding_id}`)) {
        seen.add(`:${mark.finding_id}`);
        findingIds.add(mark.finding_id);
        unplaced.push(mark);
      }
      continue;
    }
    for (const drawingId of drawingIds) {
      const mark = findingMarkFrom(row, drawingId);
      if (!mark || seen.has(`${drawingId}:${mark.finding_id}`)) continue;
      seen.add(`${drawingId}:${mark.finding_id}`);
      findingIds.add(mark.finding_id);
      let group = groups.get(drawingId);
      if (!group) {
        group = { drawing_id: drawingId, drawing_title: null, drawing_number: null, marks: [] };
        groups.set(drawingId, group);
      }
      group.drawing_title ??=
        mark.evidence.find((item) => item.drawing_id === drawingId && item.drawing_title)?.drawing_title ?? null;
      group.drawing_number ??=
        mark.evidence.find((item) => item.drawing_id === drawingId && item.drawing_number)?.drawing_number ?? null;
      group.marks.push(mark);
    }
  }
  const order = new Map(sheetOrder.map((id, index) => [id, index]));
  const rank = (id: string): number => order.get(id) ?? Number.MAX_SAFE_INTEGER;
  const sorted = [...groups.values()].sort(
    (a, b) => rank(a.drawing_id) - rank(b.drawing_id) || a.drawing_id.localeCompare(b.drawing_id),
  );
  for (const group of sorted) group.marks.sort(compareMarks);
  unplaced.sort(compareMarks);
  return { groups: sorted, unplaced, total: findingIds.size };
}

export function normalizeRevealCommand(
  command: Partial<DisplayCommand> | null | undefined,
): { ok: true; reveal: NormalizedReveal } | { ok: false; reason: string } {
  const row = record(command);
  if (!row || row.action !== "reveal_findings") return { ok: false, reason: "invalid_input" };
  const requestId = text(row.request_id);
  const drawingId = text(row.drawing_id);
  if (!requestId || !drawingId) return { ok: false, reason: "invalid_input" };
  if (row.items != null && !Array.isArray(row.items)) return { ok: false, reason: "invalid_input" };
  const items: FindingMark[] = [];
  const seen = new Set<string>();
  for (const raw of (row.items as unknown[] | null | undefined) ?? []) {
    const mark = findingMarkFrom(record(raw), drawingId, { revealed: true, boxesAreForDrawing: true });
    if (!mark || seen.has(mark.finding_id)) continue;
    seen.add(mark.finding_id);
    items.push(mark);
  }
  const regionId = text(row.region_id);
  return {
    ok: true,
    reveal: {
      request_id: requestId,
      project_id: text(row.project_id),
      drawing_id: drawingId,
      region_id: regionId,
      render_kind: row.render_kind === "working_set" && regionId ? "working_set" : "sheet",
      overlay_mode: row.overlay_mode === "append" ? "append" : "replace",
      items,
      focus_finding_id: text(row.focus_finding_id),
      focus_bbox: normalizeWorldBox(row.focus_bbox),
      resolved_title: text(row.resolved_title),
      drawing_number: formalSheetNumber(row.drawing_number),
    },
  };
}

/** drawing_id → formal sheet number, from whatever evidence the marks carry. */
export function sheetNumbersOf(marks: readonly FindingMark[]): Record<string, string> {
  const numbers: Record<string, string> = {};
  for (const mark of marks) {
    for (const item of mark.evidence) if (item.drawing_number) numbers[item.drawing_id] = item.drawing_number;
  }
  return numbers;
}

function mergeOne(prior: FindingMark, next: FindingMark): FindingMark {
  return {
    ...prior,
    severity: next.severity,
    category: next.category || prior.category,
    label: next.label || prior.label,
    title: next.title || prior.title,
    reason: next.reason ?? prior.reason,
    suggestion: next.suggestion ?? prior.suggestion,
    plan_quote: next.plan_quote ?? prior.plan_quote,
    plan_section: next.plan_section ?? prior.plan_section,
    plan_title: next.plan_title ?? prior.plan_title,
    inbox_entry_id: next.inbox_entry_id ?? prior.inbox_entry_id,
    recorded_at: next.recorded_at ?? prior.recorded_at,
    boxes: next.boxes.length ? next.boxes : prior.boxes,
    evidence: next.evidence.length ? next.evidence : prior.evidence,
    assist_basis: next.assist_basis.length ? next.assist_basis : prior.assist_basis,
    revealed: prior.revealed || next.revealed,
  };
}

/**
 * Union by finding_id, keeping first-seen order. `overlay` wins field by field
 * but never blanks out what `base` knew: a reveal item carries no evidence
 * handles, the stored copy does, and the popover wants both.
 */
export function mergeMarks(base: readonly FindingMark[], overlay: readonly FindingMark[]): FindingMark[] {
  const merged = new Map<string, FindingMark>();
  for (const mark of base) merged.set(mark.finding_id, merged.has(mark.finding_id) ? mergeOne(merged.get(mark.finding_id)!, mark) : mark);
  for (const mark of overlay) {
    const prior = merged.get(mark.finding_id);
    merged.set(mark.finding_id, prior ? mergeOne(prior, mark) : mark);
  }
  return [...merged.values()];
}

/** `replace` drops every earlier reveal, on any drawing; `append` merges into the same drawing's. */
export function applyRevealMode(
  previous: Readonly<Record<string, RevealedEntry>>,
  next: RevealedEntry,
  mode: RevealOverlayMode,
): Record<string, RevealedEntry> {
  if (mode !== "append") return { [next.drawing_id]: next };
  const prior = own(previous, next.drawing_id);
  if (!prior) return { ...previous, [next.drawing_id]: next };
  return {
    ...previous,
    [next.drawing_id]: {
      request_id: next.request_id ?? prior.request_id,
      drawing_id: next.drawing_id,
      items: mergeMarks(prior.items, next.items),
      focus_finding_id: next.focus_finding_id ?? prior.focus_finding_id,
    },
  };
}

export function unionWorldBox(boxes: readonly BoxLike[]): WorldBox | null {
  let union: WorldBox | null = null;
  for (const box of boxes) {
    if (!box.every((value) => Number.isFinite(value))) continue;
    union = union
      ? [Math.min(union[0], box[0]), Math.min(union[1], box[1]), Math.max(union[2], box[2]), Math.max(union[3], box[3])]
      : [box[0], box[1], box[2], box[3]];
  }
  return union;
}

/** Whether the box lies entirely within the frame's world view (float-noise tolerant). */
export function boxInsideView(box: BoxLike, view: BoxLike): boolean {
  const slack = Math.max(Math.abs(view[2] - view[0]), Math.abs(view[3] - view[1])) * 1e-9;
  return (
    box[0] >= view[0] - slack
    && box[1] >= view[1] - slack
    && box[2] <= view[2] + slack
    && box[3] <= view[3] + slack
  );
}

export function clipBoxToView(box: BoxLike, view: BoxLike): WorldBox | null {
  const xmin = Math.max(box[0], Math.min(view[0], view[2]));
  const ymin = Math.max(box[1], Math.min(view[1], view[3]));
  const xmax = Math.min(box[2], Math.max(view[0], view[2]));
  const ymax = Math.min(box[3], Math.max(view[1], view[3]));
  return xmin <= xmax && ymin <= ymax ? [xmin, ymin, xmax, ymax] : null;
}

/**
 * Marks as a frame can show them: a working set covers only part of a sheet,
 * so boxes are clipped to its view and marks left with no box drop out
 * (otherwise they would float on the blank canvas beyond the image).
 */
export function marksInView(marks: readonly FindingMark[], view: BoxLike | null | undefined): FindingMark[] {
  if (!view) return [];
  return marks.flatMap((mark) => {
    const boxes = mark.boxes.flatMap((box) => {
      const clipped = clipBoxToView(box, view);
      return clipped ? [clipped] : [];
    });
    return boxes.length ? [{ ...mark, boxes }] : [];
  });
}

function growTo(box: WorldBox, minSide: number): WorldBox {
  const cx = (box[0] + box[2]) / 2;
  const cy = (box[1] + box[3]) / 2;
  const halfW = Math.max(box[2] - box[0], minSide) / 2;
  const halfH = Math.max(box[3] - box[1], minSide) / 2;
  return [cx - halfW, cy - halfH, cx + halfW, cy + halfH];
}

function clampSpan(lo: number, hi: number, min: number, max: number): [number, number] {
  if (hi - lo >= max - min) return [min, max];
  if (lo < min) return [min, min + (hi - lo)];
  if (hi > max) return [max - (hi - lo), max];
  return [lo, hi];
}

/**
 * Focus box for findings: a 40% margin on every side, then each side grown to
 * at least 18% of the frame's short side, clamped into the frame. A single
 * note line is tiny next to a sheet; without the floor it fills the screen and
 * the reader loses the drawing around it.
 */
export function focusBoxForBoxes(
  boxes: readonly BoxLike[],
  view: BoxLike | null,
  options: { marginRatio?: number; minSideRatio?: number } = {},
): WorldBox | null {
  const union = unionWorldBox(boxes);
  if (!union) return null;
  const ratio = options.marginRatio ?? FOCUS_MARGIN_RATIO;
  const width = union[2] - union[0];
  const height = union[3] - union[1];
  let box: WorldBox = [union[0] - width * ratio, union[1] - height * ratio, union[2] + width * ratio, union[3] + height * ratio];
  if (!view) return box;
  const shortSide = Math.min(Math.abs(view[2] - view[0]), Math.abs(view[3] - view[1]));
  box = growTo(box, shortSide * (options.minSideRatio ?? FOCUS_MIN_SIDE_RATIO));
  const [xmin, xmax] = clampSpan(box[0], box[2], Math.min(view[0], view[2]), Math.max(view[0], view[2]));
  const [ymin, ymax] = clampSpan(box[1], box[3], Math.min(view[1], view[3]), Math.max(view[1], view[3]));
  return [xmin, ymin, xmax, ymax];
}

/** Focus box for `boxes` plus the part of them the frame draws, which must stay on screen. */
export function focusFrameForBoxes(boxes: readonly BoxLike[], view: BoxLike | null): FocusFrame | null {
  const frame = focusBoxForBoxes(boxes, view);
  const drawn = view
    ? boxes.flatMap((box) => {
      const clipped = clipBoxToView(box, view);
      return clipped ? [clipped] : [];
    })
    : boxes;
  const keep = unionWorldBox(drawn) ?? unionWorldBox(boxes);
  return frame && keep ? { frame, keep } : null;
}

/** The most severe finding; the named focus wins among equally severe ones. */
export function mostSevereMark(marks: readonly FindingMark[], focusFindingId: string | null): FindingMark | null {
  const sorted = [...marks].sort(compareMarks);
  const top = sorted[0];
  if (!top) return null;
  const focus = marks.find((mark) => mark.finding_id === focusFindingId);
  return focus && severityRank(focus.severity) === severityRank(top.severity) ? focus : top;
}

/**
 * Frames a reveal can use, best first: every revealed box together, then the
 * most severe finding alone. The canvas takes the first that fits its
 * drawer-free area (coords.chooseFocusViewport). `fallback` (the bridge's
 * focus_bbox) stands in only when no item carries a box.
 */
export function revealFocusFrames(
  items: readonly FindingMark[],
  focusFindingId: string | null,
  view: BoxLike | null,
  fallback: BoxLike | null = null,
): FocusFrame[] {
  const boxed = items.filter((item) => item.boxes.length > 0);
  const frames = !boxed.length
    ? [fallback ? focusFrameForBoxes([fallback], view) : null]
    : [
      focusFrameForBoxes(boxed.flatMap((item) => item.boxes), view),
      boxed.length > 1 ? focusFrameForBoxes(mostSevereMark(boxed, focusFindingId)?.boxes ?? [], view) : null,
    ];
  return frames.filter((frame): frame is FocusFrame => frame !== null);
}

/**
 * The finding whose box holds the world point. The smallest box wins, as in the
 * pick path, so a small box nested in a large one stays reachable; severity
 * breaks ties.
 */
export function findingAtWorld(
  marks: readonly FindingMark[],
  x: number,
  y: number,
  padWorld = 0,
): FindingMark | null {
  let best: FindingMark | null = null;
  let bestArea = Number.POSITIVE_INFINITY;
  let bestRank = -1;
  for (const mark of marks) {
    const rank = severityRank(mark.severity);
    for (const box of mark.boxes) {
      if (x < box[0] - padWorld || x > box[2] + padWorld || y < box[1] - padWorld || y > box[3] + padWorld) {
        continue;
      }
      const area = (box[2] - box[0]) * (box[3] - box[1]);
      if (area < bestArea || (area === bestArea && rank > bestRank)) {
        best = mark;
        bestArea = area;
        bestRank = rank;
      }
    }
  }
  return best;
}

/** ui/state shown_finding_ids: drawable marks only, most severe first, capped. */
export function shownFindingIds(marks: readonly FindingMark[], limit = SHOWN_IDS_MAX): string[] {
  return [...marks]
    .filter((mark) => mark.boxes.length > 0)
    .sort(compareMarks)
    .slice(0, limit)
    .map((mark) => mark.finding_id);
}

export type ScreenRect = { left: number; top: number; width: number; height: number };
export type ChipBox = ScreenRect & { id: string };
export type ChipRequest = { id: string; anchor: ScreenRect; width: number; height: number };

/** Rough on-screen width of a chip label (CSS caps chips at CHIP_MAX_WIDTH); only used for placement. */
export function estimateChipWidth(label: string, fontPx = 11): number {
  let width = 0;
  for (const char of label) width += /[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]/.test(char) ? fontPx : fontPx * 0.6;
  return Math.min(CHIP_MAX_WIDTH, Math.ceil(width) + 16);
}

function overlapArea(a: ScreenRect, b: ScreenRect): number {
  const width = Math.min(a.left + a.width, b.left + b.width) - Math.max(a.left, b.left);
  const height = Math.min(a.top + a.height, b.top + b.height) - Math.max(a.top, b.top);
  return width > 0 && height > 0 ? width * height : 0;
}

function areaOutside(rect: ScreenRect, bounds: ScreenRect): number {
  const inside =
    rect.left >= bounds.left
    && rect.top >= bounds.top
    && rect.left + rect.width <= bounds.left + bounds.width
    && rect.top + rect.height <= bounds.top + bounds.height;
  return inside ? 0 : rect.width * rect.height - overlapArea(rect, bounds);
}

/**
 * Greedy chip placement in screen space, in request order (most important
 * first). Each chip tries just above its anchor box, then just below, then
 * left of it, and takes the first spot that covers no mark box, no placed chip
 * and nothing outside `bounds`. When every spot covers something (a dense
 * cluster at full-sheet zoom) the least-covered one wins.
 */
export function placeChips(
  requests: readonly ChipRequest[],
  boxes: readonly ScreenRect[],
  options: { gap?: number; bounds?: ScreenRect | null } = {},
): ChipBox[] {
  const gap = options.gap ?? 2;
  const bounds = options.bounds ?? null;
  const placed: ChipBox[] = [];
  for (const { id, anchor, width, height } of requests) {
    const spots: ChipBox[] = [
      { id, left: anchor.left, top: anchor.top - height - gap, width, height },
      { id, left: anchor.left, top: anchor.top + anchor.height + gap, width, height },
      { id, left: anchor.left - width - gap, top: anchor.top, width, height },
    ];
    let best = spots[0];
    let bestCost = Number.POSITIVE_INFINITY;
    for (const spot of spots) {
      let cost = bounds ? areaOutside(spot, bounds) : 0;
      for (const box of boxes) cost += overlapArea(spot, box);
      for (const chip of placed) cost += overlapArea(spot, chip);
      if (cost < bestCost) {
        best = spot;
        bestCost = cost;
      }
      if (cost < 0.5) break;
    }
    placed.push(best);
  }
  return placed;
}
