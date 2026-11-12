/**
 * Messages that tie the 3D viewer to the 2D drawings.
 *
 * Viewer → host, `cdm-shower3d-open-source`: a component card names the
 * drawings the component was read from and the CAD handles of its entities;
 * the host opens that sheet in the 2D view and highlights those entities.
 *
 * Host → viewer, `cdm-shower3d-findings`: the project's review findings with
 * the drawing entities each one cites; the viewer pins a finding on the
 * components read from those entities.
 *
 * Viewer → host, `cdm-shower3d-open-finding`: a finding on a component card;
 * the host opens the finding on its sheet.
 *
 * The viewer runs in a sandboxed iframe, so nothing it sends is trusted: ids
 * are strings or dropped, lists are bounded.
 */

export const SCENE_SOURCE_TYPE = "cdm-shower3d-open-source";
export const SCENE_FINDINGS_TYPE = "cdm-shower3d-findings";
export const SCENE_FINDING_TYPE = "cdm-shower3d-open-finding";

const MAX_DRAWINGS = 16;
const MAX_HANDLES = 512;
const MAX_TEXT = 200;

export type SceneSourcePayload = {
  scene_object_id: string;
  component_id: string | null;
  /** The drawing the user asked for first, then the component's other source drawings. */
  drawing_ids: string[];
  handles: string[];
  label: string | null;
  family: string | null;
};

export type SceneSourceMessage =
  | { kind: "open"; payload: SceneSourcePayload }
  | { kind: "ignore" };

function cleanText(value: unknown): string {
  return typeof value === "string" ? value.trim().slice(0, MAX_TEXT) : "";
}

function cleanList(value: unknown, limit: number): string[] {
  if (!Array.isArray(value)) return [];
  const out: string[] = [];
  for (const item of value) {
    const text = cleanText(item);
    if (text && !out.includes(text)) out.push(text);
    if (out.length >= limit) break;
  }
  return out;
}

export function classifySceneSourceMessage(data: unknown): SceneSourceMessage {
  if (!data || typeof data !== "object") return { kind: "ignore" };
  const record = data as Record<string, unknown>;
  if (record.type !== SCENE_SOURCE_TYPE) return { kind: "ignore" };
  const sceneObjectId = cleanText(record.scene_object_id);
  const asked = cleanText(record.drawing_id);
  const drawingIds = cleanList([asked, ...(Array.isArray(record.drawing_ids) ? record.drawing_ids : [])], MAX_DRAWINGS);
  if (!sceneObjectId || !drawingIds.length) return { kind: "ignore" };
  return {
    kind: "open",
    payload: {
      scene_object_id: sceneObjectId,
      component_id: cleanText(record.component_id) || null,
      drawing_ids: drawingIds,
      handles: cleanList(record.handles, MAX_HANDLES),
      label: cleanText(record.label) || null,
      family: cleanText(record.family) || null,
    },
  };
}

/** The first source drawing this project has a sheet for. */
export function chooseSourceDrawing(drawingIds: readonly string[], sheetIds: readonly string[]): string | null {
  const known = new Set(sheetIds);
  return drawingIds.find((id) => known.has(id)) ?? null;
}

function foldHandle(handle: string): string {
  return handle.trim().toUpperCase();
}

/** Hit-index entities drawn from the component's CAD handles, in index order. */
export function matchSourceEntities<T extends { handle: string | null }>(
  entities: readonly T[],
  handles: readonly string[],
): T[] {
  const wanted = new Set(handles.map(foldHandle).filter(Boolean));
  if (!wanted.size) return [];
  return entities.filter((entity) => typeof entity.handle === "string" && wanted.has(foldHandle(entity.handle)));
}

export type SourceJumpOutcome =
  | { status: "highlighted"; matched: number; wanted: number }
  | { status: "opened_without_handles" }
  | { status: "opened_without_index" }
  | { status: "opened_no_match"; wanted: number }
  | { status: "unknown_drawing" };

/** What the 2D view tells the user after a jump; null when there is nothing to add. */
export function sourceJumpHint(outcome: SourceJumpOutcome, label: string | null): string | null {
  const name = label ? `「${label}」` : "该构件";
  if (outcome.status === "highlighted") {
    return outcome.matched < outcome.wanted
      ? `${name}的来源图元 ${outcome.wanted} 个，本页点选索引里找到 ${outcome.matched} 个`
      : null;
  }
  if (outcome.status === "opened_without_handles") return `已打开${name}的来源图；场景包没有带图元句柄，无法高亮`;
  if (outcome.status === "opened_without_index") return `已打开${name}的来源图；本页点选索引未就绪，无法高亮来源图元`;
  if (outcome.status === "opened_no_match") return `已打开${name}的来源图；本页点选索引里没有它的 ${outcome.wanted} 个来源图元`;
  return `本工程没有${name}的来源图`;
}

export type SceneFindingInput = {
  finding_id: string;
  drawing_id: string;
  severity: string;
  title: string;
  evidence: readonly { drawing_id: string; handles: readonly string[] }[];
};

export type SceneFindingsMessage = {
  type: typeof SCENE_FINDINGS_TYPE;
  findings: {
    finding_id: string;
    title: string;
    severity: string;
    drawing_id: string;
    evidence: { drawing_id: string; handles: string[] }[];
  }[];
};

const MAX_FINDINGS = 2000;

/**
 * The review findings the viewer can place: each with the drawing entities it
 * cites. A finding that cites no entity has nothing to be joined by and is
 * left out; it stays on its sheet in the 2D view.
 */
export function sceneFindingsMessage(marks: readonly SceneFindingInput[]): SceneFindingsMessage {
  const findings: SceneFindingsMessage["findings"] = [];
  const seen = new Set<string>();
  for (const mark of marks) {
    if (findings.length >= MAX_FINDINGS) break;
    if (!mark.finding_id || seen.has(mark.finding_id)) continue;
    const evidence = mark.evidence
      .map((entry) => ({ drawing_id: entry.drawing_id, handles: cleanList([...entry.handles], MAX_HANDLES) }))
      .filter((entry) => entry.drawing_id && entry.handles.length > 0);
    if (!evidence.length) continue;
    seen.add(mark.finding_id);
    findings.push({
      finding_id: mark.finding_id,
      title: mark.title,
      severity: mark.severity,
      drawing_id: mark.drawing_id || evidence[0].drawing_id,
      evidence,
    });
  }
  return { type: SCENE_FINDINGS_TYPE, findings };
}

export type SceneFindingMessage =
  | { kind: "open"; finding_id: string; drawing_id: string }
  | { kind: "ignore" };

export function classifySceneFindingMessage(data: unknown): SceneFindingMessage {
  if (!data || typeof data !== "object") return { kind: "ignore" };
  const record = data as Record<string, unknown>;
  if (record.type !== SCENE_FINDING_TYPE) return { kind: "ignore" };
  const findingId = cleanText(record.finding_id);
  const drawingId = cleanText(record.drawing_id);
  if (!findingId || !drawingId) return { kind: "ignore" };
  return { kind: "open", finding_id: findingId, drawing_id: drawingId };
}
