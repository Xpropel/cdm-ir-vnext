import assert from "node:assert/strict";
import {
  SCENE_FINDING_TYPE,
  SCENE_FINDINGS_TYPE,
  SCENE_SOURCE_TYPE,
  chooseSourceDrawing,
  classifySceneFindingMessage,
  classifySceneSourceMessage,
  matchSourceEntities,
  sceneFindingsMessage,
  sourceJumpHint,
} from "./sceneSourceMessage.ts";

// The message the viewer's info card posts: the asked drawing leads the list.
assert.deepEqual(
  classifySceneSourceMessage({
    type: SCENE_SOURCE_TYPE,
    scene_object_id: "scene-object:1",
    component_id: "cmp:column:1",
    drawing_id: "57F92",
    drawing_ids: ["57C41", "57F92", "57C41"],
    handles: ["4B4AB", " 4b6c4 ", "", 7, "4B4AB"],
    label: "KZ-16",
    family: "column",
  }),
  {
    kind: "open",
    payload: {
      scene_object_id: "scene-object:1",
      component_id: "cmp:column:1",
      drawing_ids: ["57F92", "57C41"],
      handles: ["4B4AB", "4b6c4"],
      label: "KZ-16",
      family: "column",
    },
  },
);

// An indicative member's card (drawn for orientation, awaiting confirmation) cites the drawing
// entities its note rests on. The viewer posts them in the same message: one drawing, the
// cited handles, the member's own id. A material-table sheet the member was not read from is
// opened like any other source drawing.
assert.deepEqual(
  classifySceneSourceMessage({
    type: SCENE_SOURCE_TYPE,
    scene_object_id: "cmp:beam:indicative-roof-1",
    component_id: "cmp:beam:indicative-roof-1",
    drawing_id: "25A49",
    drawing_ids: ["25A49"],
    handles: ["364B2", "364B6", "364BA", "364BE"],
    label: "WKL16",
    family: "beam",
  }),
  {
    kind: "open",
    payload: {
      scene_object_id: "cmp:beam:indicative-roof-1",
      component_id: "cmp:beam:indicative-roof-1",
      drawing_ids: ["25A49"],
      handles: ["364B2", "364B6", "364BA", "364BE"],
      label: "WKL16",
      family: "beam",
    },
  },
);

// Only `drawing_ids` (no asked drawing) is enough; optional fields default to null.
assert.deepEqual(
  classifySceneSourceMessage({ type: SCENE_SOURCE_TYPE, scene_object_id: "s", drawing_ids: ["A"] }),
  {
    kind: "open",
    payload: { scene_object_id: "s", component_id: null, drawing_ids: ["A"], handles: [], label: null, family: null },
  },
);

// Foreign or incomplete messages change nothing.
for (const data of [
  null,
  "cdm-shower3d-open-source",
  { type: "cdm-interactor-pick", scene_object_id: "s", drawing_id: "A" },
  { type: SCENE_SOURCE_TYPE, drawing_id: "A" },
  { type: SCENE_SOURCE_TYPE, scene_object_id: "s" },
  { type: SCENE_SOURCE_TYPE, scene_object_id: "s", drawing_id: 5, drawing_ids: "A" },
  { type: SCENE_SOURCE_TYPE, scene_object_id: { id: 1 }, drawing_id: "A" },
]) {
  assert.deepEqual(classifySceneSourceMessage(data), { kind: "ignore" });
}

// A sandboxed frame cannot flood the host: lists are bounded.
const flood = classifySceneSourceMessage({
  type: SCENE_SOURCE_TYPE,
  scene_object_id: "s",
  drawing_ids: Array.from({ length: 400 }, (_, index) => `D${index}`),
  handles: Array.from({ length: 5000 }, (_, index) => `H${index}`),
  label: "x".repeat(5000),
});
assert.equal(flood.kind, "open");
assert.equal(flood.payload.drawing_ids.length, 16);
assert.equal(flood.payload.handles.length, 512);
assert.equal(flood.payload.label.length, 200);

// The first source drawing the project has a sheet for.
assert.equal(chooseSourceDrawing(["57F92", "57C41"], ["239FD", "57C41", "57F92"]), "57F92");
assert.equal(chooseSourceDrawing(["GONE", "57C41"], ["239FD", "57C41"]), "57C41");
assert.equal(chooseSourceDrawing(["GONE"], ["239FD"]), null);
assert.equal(chooseSourceDrawing([], ["239FD"]), null);

// Handles match whatever their case; entities without a handle never match.
const entities = [
  { object_id: "cad-entity:57C41:4B4AB", handle: "4B4AB", bbox: [0, 0, 1, 1] },
  { object_id: "cad-entity:57C41:4b6c4", handle: "4b6c4", bbox: [2, 2, 3, 3] },
  { object_id: "cad-entity:57C41:FFFF", handle: "FFFF", bbox: [5, 5, 6, 6] },
  { object_id: "plan-locate:1", handle: null, bbox: [0, 0, 9, 9] },
];
assert.deepEqual(
  matchSourceEntities(entities, ["4b4ab", "4B6C4", "0000"]).map((entity) => entity.handle),
  ["4B4AB", "4b6c4"],
);
assert.deepEqual(matchSourceEntities(entities, []), []);
assert.deepEqual(matchSourceEntities(entities, ["", "  "]), []);
assert.deepEqual(matchSourceEntities([], ["4B4AB"]), []);

// The user is told only what the highlight does not already show.
assert.equal(sourceJumpHint({ status: "highlighted", matched: 2, wanted: 2 }, "KZ-16"), null);
assert.match(sourceJumpHint({ status: "highlighted", matched: 1, wanted: 2 }, "KZ-16"), /KZ-16.*2 个.*1 个/);
assert.match(sourceJumpHint({ status: "opened_without_handles" }, null), /该构件.*句柄/);
assert.match(sourceJumpHint({ status: "opened_without_index" }, "KL3"), /KL3.*点选索引未就绪/);
assert.match(sourceJumpHint({ status: "opened_no_match", wanted: 3 }, "KL3"), /3 个来源图元/);
assert.match(sourceJumpHint({ status: "unknown_drawing" }, "KL3"), /没有「KL3」的来源图/);

// Review findings for the viewer: only what it can join by drawing entity, once each.
const mark = (id, evidence, extra = {}) => ({
  finding_id: id, drawing_id: "57C41", severity: "major", title: `finding ${id}`, evidence, ...extra,
});
assert.deepEqual(
  sceneFindingsMessage([
    mark("F1", [{ drawing_id: "57C41", handles: ["4B4AB", "4B4AB", " 4B6C4 "] }, { drawing_id: "57F92", handles: [] }]),
    mark("F2", []),
    mark("F3", [{ drawing_id: "", handles: ["AAAA"] }]),
    mark("F1", [{ drawing_id: "57C41", handles: ["FFFF"] }]),
    mark("F4", [{ drawing_id: "239FD", handles: ["BEEF"] }], { drawing_id: "" }),
    mark("", [{ drawing_id: "57C41", handles: ["AAAA"] }]),
  ]),
  {
    type: SCENE_FINDINGS_TYPE,
    findings: [
      {
        finding_id: "F1", title: "finding F1", severity: "major", drawing_id: "57C41",
        evidence: [{ drawing_id: "57C41", handles: ["4B4AB", "4B6C4"] }],
      },
      {
        finding_id: "F4", title: "finding F4", severity: "major", drawing_id: "239FD",
        evidence: [{ drawing_id: "239FD", handles: ["BEEF"] }],
      },
    ],
  },
);
assert.deepEqual(sceneFindingsMessage([]), { type: SCENE_FINDINGS_TYPE, findings: [] });
assert.equal(
  sceneFindingsMessage(
    Array.from({ length: 2500 }, (_, index) => mark(`F${index}`, [{ drawing_id: "D", handles: ["H"] }])),
  ).findings.length,
  2000,
);

// A finding on a component card asks for its sheet.
assert.deepEqual(
  classifySceneFindingMessage({ type: SCENE_FINDING_TYPE, finding_id: " RF-1 ", drawing_id: "57C41", scene_object_id: "s" }),
  { kind: "open", finding_id: "RF-1", drawing_id: "57C41" },
);
for (const data of [
  null,
  { type: SCENE_SOURCE_TYPE, finding_id: "RF-1", drawing_id: "57C41" },
  { type: SCENE_FINDING_TYPE, finding_id: "RF-1" },
  { type: SCENE_FINDING_TYPE, drawing_id: "57C41" },
  { type: SCENE_FINDING_TYPE, finding_id: 7, drawing_id: "57C41" },
]) {
  assert.deepEqual(classifySceneFindingMessage(data), { kind: "ignore" });
}

console.log("sceneSourceMessage classification tests passed");
