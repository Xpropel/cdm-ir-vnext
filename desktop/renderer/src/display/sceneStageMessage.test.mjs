import assert from "node:assert/strict";
import {
  SCENE_SCREENSHOT_TYPE,
  classifySceneScreenshotMessage,
  storeyHintCommand,
} from "./sceneStageMessage.ts";

// Opening the 3D view from a sheet tells the viewer which sheet: it goes to that storey.
const open = { visible: true, buildingMode: false, drawingId: "6BDC25", lastDrawingId: "" };
assert.deepEqual(storeyHintCommand(open), { action: "storey", drawing_id: "6BDC25" });
assert.deepEqual(storeyHintCommand({ ...open, drawingId: " 6BDC25 " }), { action: "storey", drawing_id: "6BDC25" });
// once per sheet: back and forth on the same sheet keeps what the user chose in the viewer
assert.equal(storeyHintCommand({ ...open, lastDrawingId: "6BDC25" }), null);
assert.deepEqual(storeyHintCommand({ ...open, lastDrawingId: "57C41" }), { action: "storey", drawing_id: "6BDC25" });
// nothing while the 3D view is hidden, with no sheet open, or in the whole-building mode
assert.equal(storeyHintCommand({ ...open, visible: false }), null);
assert.equal(storeyHintCommand({ ...open, drawingId: "" }), null);
assert.equal(storeyHintCommand({ ...open, drawingId: "   " }), null);
assert.equal(storeyHintCommand({ ...open, buildingMode: true }), null);

// The viewer hands its screenshot to the host as a PNG data URL.
const png = "data:image/png;base64,iVBORw0KGgo=";
assert.deepEqual(
  classifySceneScreenshotMessage({ type: SCENE_SCREENSHOT_TYPE, name: "3d_4.150_3200x2000.png", width: 3200, height: 2000, data_url: png }),
  { kind: "save", name: "3d_4.150_3200x2000.png", data_url: png, width: 3200, height: 2000 },
);
// the frame is not trusted with a path or an extension
assert.equal(classifySceneScreenshotMessage({ type: SCENE_SCREENSHOT_TYPE, name: "../../etc/passwd", data_url: png }).name, "passwd.png");
assert.equal(classifySceneScreenshotMessage({ type: SCENE_SCREENSHOT_TYPE, name: "C:\\x\\..\\a b.exe", data_url: png }).name, "a_b.exe.png");
assert.equal(classifySceneScreenshotMessage({ type: SCENE_SCREENSHOT_TYPE, name: "..png", data_url: png }).name, "png.png");
assert.equal(classifySceneScreenshotMessage({ type: SCENE_SCREENSHOT_TYPE, name: 7, data_url: png }).name, "3d.png");
assert.equal(classifySceneScreenshotMessage({ type: SCENE_SCREENSHOT_TYPE, data_url: png }).name, "3d.png");
assert.equal(classifySceneScreenshotMessage({ type: SCENE_SCREENSHOT_TYPE, name: "层".repeat(200), data_url: png }).name.length, 84);
assert.deepEqual(
  classifySceneScreenshotMessage({ type: SCENE_SCREENSHOT_TYPE, name: "a.png", width: "wide", height: -4, data_url: png }),
  { kind: "save", name: "a.png", data_url: png, width: 0, height: 0 },
);
for (const data of [
  null,
  "cdm-shower3d-screenshot",
  { type: "cdm-shower3d-ready", data_url: png },
  { type: SCENE_SCREENSHOT_TYPE },
  { type: SCENE_SCREENSHOT_TYPE, data_url: 7 },
  { type: SCENE_SCREENSHOT_TYPE, data_url: "data:image/png;base64," },
  { type: SCENE_SCREENSHOT_TYPE, data_url: "data:text/html;base64,PGI+" },
  { type: SCENE_SCREENSHOT_TYPE, data_url: "https://example.com/a.png" },
  { type: SCENE_SCREENSHOT_TYPE, data_url: "javascript:alert(1)" },
]) {
  assert.deepEqual(classifySceneScreenshotMessage(data), { kind: "ignore" });
}

console.log("sceneStageMessage tests passed");
