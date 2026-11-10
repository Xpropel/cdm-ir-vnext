import assert from "node:assert/strict";
import { classifyScenePickMessage } from "./scenePickMessage.ts";

// A real pick keeps the exact extraction the host used before: solid_id only
// when it is a string, building_object_ids filtered down to strings.
assert.deepEqual(
  classifyScenePickMessage({
    type: "cdm-interactor-pick",
    scene_object_id: "scene:1",
    solid_id: "solid:9",
    building_object_ids: ["bo:1", 7, null, "bo:2"],
  }),
  {
    kind: "pick",
    payload: {
      scene_object_id: "scene:1",
      solid_id: "solid:9",
      building_object_ids: ["bo:1", "bo:2"],
    },
  },
);
assert.deepEqual(
  classifyScenePickMessage({ type: "cdm-interactor-pick", scene_object_id: "scene:1" }),
  {
    kind: "pick",
    payload: { scene_object_id: "scene:1", solid_id: undefined, building_object_ids: undefined },
  },
);

// An empty marquee posts multi=true with a blank id; a click on empty canvas
// posts a blank id alone. Both mean the viewer cleared its selection.
assert.deepEqual(
  classifyScenePickMessage({
    type: "cdm-interactor-pick",
    multi: true,
    scene_object_id: "",
    scene_object_ids: [],
    building_object_ids: [],
  }),
  { kind: "clear" },
);
assert.deepEqual(
  classifyScenePickMessage({ type: "cdm-interactor-pick", scene_object_id: "" }),
  { kind: "clear" },
);
assert.deepEqual(
  classifyScenePickMessage({ type: "cdm-interactor-pick", scene_object_id: "   " }),
  { kind: "clear" },
);

// Foreign or malformed payloads must not wipe a live selection.
assert.deepEqual(classifyScenePickMessage({ type: "cdm-interactor-pick" }), { kind: "ignore" });
assert.deepEqual(
  classifyScenePickMessage({ type: "cdm-interactor-pick", scene_object_id: 42 }),
  { kind: "ignore" },
);
assert.deepEqual(classifyScenePickMessage(null), { kind: "ignore" });
assert.deepEqual(classifyScenePickMessage("pick"), { kind: "ignore" });

console.log("scenePickMessage.test.mjs passed");
