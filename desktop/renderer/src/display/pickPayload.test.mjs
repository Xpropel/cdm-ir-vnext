import assert from "node:assert/strict";
import {
  activeObjectFromHit,
  formatPickPayload,
  pickContextLine,
  withPickContext,
} from "./pickPayload.ts";

// Axis line 38736 as it sits in the structure-main cache: 560 world units of a
// sheet whose grid bays are 32.5 apart, so its bbox centre is bays away from
// any click that is not dead centre. The click must survive verbatim --
// dropping it is what made the backend adopt the wrong grid intersection.
{
  const line = {
    object_id: "cad-entity:frame-standard_rect_frame-170A6:38736",
    handle: "38736",
    instance_id: null,
    dxf: "LINE",
    kind: "stroke",
    bbox: [39466.578584, 144823.531338, 39466.578584, 145383.531338],
    label: "3",
  };
  const click = [39466.578584, 144963.531338];
  const GRID_BAY = 32.5;
  const active = activeObjectFromHit(line, {
    drawing_id: "frame-standard_rect_frame-170A6",
    region_id: null,
    point: click,
  });
  assert.deepEqual(active.point, click);
  assert.deepEqual(active.bbox, line.bbox);
  assert.equal(active.handle, "38736");
  assert.equal(active.drawing_id, "frame-standard_rect_frame-170A6");
  assert.equal(active.object_namespace, "cad_entity");
  assert.equal(active.kind, "stroke");
  assert.equal(active.label, "3");
  assert.equal(active.fact_ref, null);
  const centre = (active.bbox[1] + active.bbox[3]) / 2;
  assert.ok(
    Math.abs(active.point[1] - centre) > GRID_BAY,
    "fixture too weak: the click must sit more than a grid bay from the bbox "
    + "centre, or carrying it proves nothing",
  );
}

// Not every pick is a click. A plan finding highlights the entity it matched by
// label; there is no cursor, so the payload says so instead of inventing one.
assert.equal(
  activeObjectFromHit(
    {
      object_id: "cad-entity:B03:5448C",
      handle: "5448C",
      instance_id: null,
      dxf: "TEXT",
      kind: "text",
      bbox: [0, 0, 10, 10],
      label: null,
    },
    { drawing_id: "B03", region_id: null, point: null, kind: "text", label: "KL1" },
  ).point,
  null,
);

const axis = {
  object_id: "cad-entity:B03:53D7F",
  object_namespace: "cad_entity",
  drawing_id: "B03",
  handle: "53D7F",
  kind: "stroke",
  bbox: [-132362.78, -12374.31, -132362.78, 1575.95],
  label: "3",
};

assert.equal(
  pickContextLine("这个对象的参数是什么？间距是多少？", axis),
  "（当前点选 handle=53D7F drawing_id=B03 kind=stroke label=3"
  + " bbox=-132362.78,-12374.31,-132362.78,1575.95）",
);
// A bare bbox resolves to the wrong axis, so the handle must survive and the
// bbox must not be rounded the way the on-screen chip rounds it.
assert.match(pickContextLine("这个对象", axis), /handle=53D7F/);
assert.match(pickContextLine("这个对象", axis), /bbox=-132362\.78,/);

// The model may hand back either side's restatement, so these have to be the
// same string. Each is what pick_context.py prints for the same active object
// (tests/test_pick_context_region.py::PickContextPointTest pins the other end):
// the point comes after the bbox, integers carry no trailing .0, and an object
// without a point says nothing rather than naming its bbox centre.
assert.equal(
  pickContextLine("这个对象", { ...axis, point: [-132362.78, -4210.5] }),
  "（当前点选 handle=53D7F drawing_id=B03 kind=stroke label=3"
  + " bbox=-132362.78,-12374.31,-132362.78,1575.95 point=-132362.78,-4210.5）",
);
// Axis 1 of sheet 42685, whose bbox centre sits exactly on axis H.
assert.equal(
  pickContextLine("这个对象", {
    handle: "4456C",
    drawing_id: "42685",
    kind: "stroke",
    bbox: [38017.04192672833, 144785.6749487006, 38017.04192672833, 145345.67494381778],
    point: [38017.04, 145230.67],
  }),
  "（当前点选 handle=4456C drawing_id=42685 kind=stroke"
  + " bbox=38017.04192672833,144785.6749487006,38017.04192672833,145345.67494381778"
  + " point=38017.04,145230.67）",
);
const whole = { handle: "X", drawing_id: "D", kind: "stroke", bbox: [0, 0, 10, 10] };
assert.equal(
  pickContextLine("这个对象", { ...whole, point: [3, 4] }),
  "（当前点选 handle=X drawing_id=D kind=stroke bbox=0,0,10,10 point=3,4）",
);
assert.equal(
  pickContextLine("这个对象", { ...whole, point: null }),
  "（当前点选 handle=X drawing_id=D kind=stroke bbox=0,0,10,10）",
);
assert.equal(
  pickContextLine("这个对象", whole),
  "（当前点选 handle=X drawing_id=D kind=stroke bbox=0,0,10,10）",
);
assert.equal(
  pickContextLine("这个对象", {
    object_id: "scene:1",
    object_namespace: "scene_object",
    drawing_id: "B03",
    scene_object_id: "scene:1",
    kind: "solid",
    building_object_ids: ["bo:42"],
  }),
  "（当前点选 drawing_id=B03 kind=solid scene_object_id=scene:1 building_object_id=bo:42）",
);
for (const text of ["这条轴线什么方向", "该图元编号", "选中的构件截面", "刚点的那个是什么"]) {
  assert.notEqual(pickContextLine(text, axis), "", `should attach pick context: ${text}`);
}
// How people actually talk about a dragged box. None of these contain 选中, so
// they go untouched if the plural terms are ever dropped from the list -- which
// is the point: a case built on 选中 stays green through that regression.
for (const text of [
  "这些构件的截面分别是多少",
  "这几根梁的配筋",
  "这一片区域里有什么",
  "这片墙体的厚度",
  "框选的那几个是什么",
  "圈中的图元有多少个",
]) {
  assert.doesNotMatch(text, /选中/, `case must not lean on 选中: ${text}`);
  assert.notEqual(pickContextLine(text, axis), "", `should attach pick context: ${text}`);
}
// No pick, or a question that is not about the selection, must stay untouched:
// plan routing owns those turns.
assert.equal(pickContextLine("这个对象的参数是什么？", null), "");
assert.equal(pickContextLine("方案里立杆间距是多少？", axis), "");
assert.equal(pickContextLine("这个方案里立杆间距是多少？", axis), "");
assert.equal(pickContextLine("KL1 的截面是多少", axis), "");
assert.equal(withPickContext("方案里立杆间距是多少？", axis), "方案里立杆间距是多少？");
assert.equal(
  withPickContext("这个对象的参数是什么？", axis),
  `${pickContextLine("这个对象的参数是什么？", axis)}\n这个对象的参数是什么？`,
);
// A resend of an already-prefixed turn must come back unchanged: the backend
// yields on the marker, so the frontend is the only place that can stop a
// second line from stacking.
const oncePrefixed = withPickContext("这个对象的参数是什么？", axis);
assert.equal(withPickContext(oncePrefixed, axis), oncePrefixed);
assert.equal(
  pickContextLine("（当前未选中任何对象：画布上没有 active_object）这个对象的参数", axis),
  "",
);
// Only the backend writes a box line, but if one ever reaches here a pick line
// on top of it would assert a pick and a box at once, which no snapshot holds.
assert.equal(
  pickContextLine("（当前框选 drawing_id=B03 bbox=1,2,3,4）这些构件的截面", axis),
  "",
);

assert.equal(formatPickPayload(null), "未点选图元");
assert.equal(formatPickPayload(undefined), "未点选图元");
assert.equal(
  formatPickPayload({
    object_id: "cad-entity:B03:53D7F",
    object_namespace: "cad_entity",
    drawing_id: "B03",
    handle: "53D7F",
    kind: "stroke",
    bbox: [-132362.78, -12374.31, -132362.78, 1575.95],
    label: "3",
  }),
  "点选 53D7F · B03 · stroke · bbox -132363,-12374,-132363,1576 · 3",
);
assert.equal(
  formatPickPayload({
    object_id: "cad-entity:B03:x",
    object_namespace: "cad_entity",
    drawing_id: "",
    handle: null,
    kind: "stroke",
  }),
  "点选 无 handle · 无 drawing_id · stroke · 无 bbox",
);
