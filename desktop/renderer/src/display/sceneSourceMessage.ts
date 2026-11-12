/**
 * The 3D viewer's "open the source drawing" message and what the host does
 * with it.
 *
 * A component card in the viewer names the drawings the component was read
 * from and the CAD handles of its entities. Its button posts
 * `cdm-shower3d-open-source`; the host opens that sheet in the 2D view and
 * highlights those entities. The viewer runs in a sandboxed iframe, so nothing
 * in the message is trusted: ids are strings or dropped, lists are bounded.
 */

export const SCENE_SOURCE_TYPE = "cdm-shower3d-open-source";
export const SCENE_VIEW_PRESETS = ["iso", "top", "front", "back", "left", "right"] as const;
export type SceneViewPreset = (typeof SCENE_VIEW_PRESETS)[number];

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
