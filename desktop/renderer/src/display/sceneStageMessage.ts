/**
 * Messages for the 3D viewer's storey switcher and its screenshot button.
 *
 * Host → viewer, camera action `storey`: the sheet that is open in the 2D
 * view. The viewer knows which storey each drawing shows (most of the members
 * read from a floor plan sit on one storey) and goes there; for a sheet that
 * belongs to no single storey it stays where it is.
 *
 * Viewer → host, `cdm-shower3d-screenshot`: a PNG of the view as a data URL.
 * The viewer runs in a sandboxed iframe and may not download, so the host
 * saves the file. Nothing the frame sends is trusted: the name is reduced to
 * a plain file name and only a PNG data URL of bounded size is accepted.
 */

export const SCENE_SCREENSHOT_TYPE = "cdm-shower3d-screenshot";

const PNG_PREFIX = "data:image/png;base64,";
/** About 96 MB of PNG; a 3840-wide capture is a few MB. */
const MAX_DATA_URL = 128 * 1024 * 1024;
const MAX_NAME = 80;

export type SceneStoreyCommand = { action: "storey"; drawing_id: string };

export type StoreyHintInput = {
  /** The 3D view is on screen. */
  visible: boolean;
  /** The whole-building mode owns the 3D view: it shows the panorama. */
  buildingMode: boolean;
  /** The sheet open in the 2D view. */
  drawingId: string;
  /** The sheet the viewer was last told about. */
  lastDrawingId: string;
};

/**
 * What to tell the viewer when the 3D view opens from a sheet: once per
 * sheet, so that flipping between 2D and 3D on one sheet keeps whatever the
 * user chose in the viewer.
 */
export function storeyHintCommand(input: StoreyHintInput): SceneStoreyCommand | null {
  const drawingId = typeof input.drawingId === "string" ? input.drawingId.trim() : "";
  if (!input.visible || input.buildingMode || !drawingId) return null;
  if (drawingId === input.lastDrawingId) return null;
  return { action: "storey", drawing_id: drawingId };
}

export type SceneScreenshotMessage =
  | { kind: "save"; name: string; data_url: string; width: number; height: number }
  | { kind: "ignore" };

function fileName(value: unknown): string {
  const text = typeof value === "string" ? value : "";
  const base = text.split(/[\\/]/).pop() ?? "";
  const clean = base.replace(/[^A-Za-z0-9._-]/g, "_").replace(/^\.+/, "").slice(0, MAX_NAME);
  if (!clean || clean === ".png") return "3d.png";
  return /\.png$/i.test(clean) ? clean : `${clean}.png`;
}

function pixels(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.round(value) : 0;
}

export function classifySceneScreenshotMessage(data: unknown): SceneScreenshotMessage {
  if (!data || typeof data !== "object") return { kind: "ignore" };
  const record = data as Record<string, unknown>;
  if (record.type !== SCENE_SCREENSHOT_TYPE) return { kind: "ignore" };
  const url = record.data_url;
  if (typeof url !== "string" || !url.startsWith(PNG_PREFIX)) return { kind: "ignore" };
  if (url.length <= PNG_PREFIX.length || url.length > MAX_DATA_URL) return { kind: "ignore" };
  return {
    kind: "save",
    name: fileName(record.name),
    data_url: url,
    width: pixels(record.width),
    height: pixels(record.height),
  };
}
