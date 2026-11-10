import assert from "node:assert/strict";
import {
  hitIndexAlignedWithRender,
  isHitIndexReady,
  PICK_PAD_MIN_ZOOM,
  PICK_PX,
  pickPadWorldForZoom,
  queryPoint,
} from "./hitQuery.ts";

function indexWith(entities, pad = 103.6) {
  return {
    schema_version: "1.0.0",
    project_id: "Y-7-structure",
    drawing_id: "B02",
    kind: "working_set",
    region_id: "主体1",
    dpi: 96,
    source: "shower_cache",
    cache_key: "test",
    view_xyxy: [-156571.4, 34169.1, -117281.7, 60078.8],
    pixel_size: [9186, 6057],
    y_axis: "up",
    coordinate_frame: "world",
    pick_pad_world: pad,
    alignment: "render_view",
    entities,
  };
}

function entity(object_id, bbox, kind = "stroke") {
  return { object_id, handle: object_id.split("/").pop(), instance_id: null, dxf: "LINE", kind, bbox };
}

// Regression: numbers lifted from .runtime/desktop-cache/Y-7-structure/B02/主体1@96.hit.json.
// Six zero-area parallel lines sit inside one pick pad (103.6 world units); the
// pre-fix tie-break was lexicographic object_id, which handed a click on axis
// 53D7A (y=41345.4) to neighbour 53E7D (y=41245.4). Distance must win instead.
const axis = entity("cad-entity:B02:19/4B01F/54183/53D7A", [-150062.8, 41345.4, -123112.8, 41345.4]);
const neighbourBelow = entity("cad-entity:B02:19/4B01F/53E76/53E7D", [-140562.8, 41245.4, -132562.8, 41245.4]);
const neighboursAbove = [
  entity("cad-entity:B02:19/4B01F/54B42", [-140562.8, 41395.4, -132562.8, 41395.4]),
  entity("cad-entity:B02:19/4B01F/54C67", [-140562.8, 41395.4, -132562.8, 41395.4]),
];
const parallelCluster = indexWith([neighbourBelow, axis, ...neighboursAbove]);

// Click dead on the axis line: the axis wins even though its object_id sorts last.
assert.equal(
  queryPoint(parallelCluster, -136587.8, 41345.4)?.object_id,
  axis.object_id,
  "click on the axis line must pick the axis line, not a lexicographic neighbour",
);

// Click nearer the neighbour: the nearest line wins.
assert.equal(
  queryPoint(parallelCluster, -136587.8, 41255.4)?.object_id,
  neighbourBelow.object_id,
  "a click nearer a parallel neighbour belongs to that neighbour",
);

// Exactly coincident geometry still falls back to object_id ordering.
assert.equal(
  queryPoint(parallelCluster, -136587.8, 41395.4)?.object_id,
  "cad-entity:B02:19/4B01F/54B42",
  "coincident lines keep the deterministic object_id tie-break",
);

// Area stays the primary key: a zero-area line beats an overlapping text box
// even when the click lands inside the text box, matching pre-fix behaviour.
const label = { ...entity("cad-entity:B02:AAAA", [-136787.8, 41145.4, -136387.8, 41545.4], "text"), dxf: "TEXT" };
const lineThroughLabel = indexWith([label, axis]);
assert.equal(
  queryPoint(lineThroughLabel, -136587.8, 41345.4)?.object_id,
  axis.object_id,
  "smallest area must remain the primary criterion",
);

// Regression: numbers lifted from .runtime/desktop-cache/structure-main/25D9A/sheet@96.hit.json.
// Axis 9 of that sheet ends 7e-12 world units off vertical, so its bbox has an
// area of 1.45e-9 rather than 0. Area outranks distance, so before isLineBox
// that picometre lost the line to any exactly vertical neighbour anywhere in
// the pad: 151 of 201 clicks straight down axis 9 were answered with one of
// eleven other lines. The two here are 1.25 world units apart, well inside the
// sheet's own 3.364 pad.
const offByAPicometre = entity("cad-entity:25D9A:24D39", [
  48721.45275998925, 145007.99139878852, 48721.45275998926, 145207.59331206896,
]);
const exactlyVertical = entity("cad-entity:25D9A:24BB5", [
  48720.20275998926, 145045.49139878852, 48720.20275998926, 145086.24139390572,
]);
const hairlinePair = indexWith([exactlyVertical, offByAPicometre], 3.364);
assert.equal(
  queryPoint(hairlinePair, 48721.45275998925, 145057.9)?.object_id,
  offByAPicometre.object_id,
  "a line drawn a picometre off vertical is still the line under the cursor",
);
assert.equal(
  queryPoint(hairlinePair, 48720.20275998926, 145057.9)?.object_id,
  exactlyVertical.object_id,
  "and its neighbour still wins the clicks aimed at the neighbour",
);

// The tolerance reads float noise as straightness, not thinness as noise: a
// strip a user could see and mean to click stays a shape, so a line crossing
// it still outranks it.
const thinStrip = entity("cad-entity:25D9A:HATCH", [48721.0, 145050.0, 48721.5, 145250.0], "fill");
assert.equal(
  queryPoint(indexWith([thinStrip, offByAPicometre], 3.364), 48721.45275998925, 145057.9)?.object_id,
  offByAPicometre.object_id,
  "a 0.5-unit-wide strip must keep its area and lose to the line over it",
);
assert.equal(
  queryPoint(indexWith([thinStrip]), 48721.2, 145057.9)?.object_id,
  thinStrip.object_id,
  "and must still be pickable on its own",
);

// Distance never resurrects an entity outside the pick pad.
assert.equal(
  queryPoint(indexWith([axis]), -136587.8, 41345.4 + 104.0),
  null,
  "clicks beyond pick_pad_world still miss",
);

// Sanity for the guards the pick path relies on.
assert.ok(isHitIndexReady(parallelCluster));
assert.ok(hitIndexAlignedWithRender(parallelCluster, { pixel_size: [9186, 6057] }));
assert.equal(hitIndexAlignedWithRender(parallelCluster, { pixel_size: [100, 100] }), false);

// ── Zoom-scaled pick pad ─────────────────────────────────────────────────────
// This render maps ≈4.2776 world units to one PNG pixel (25909.7 / 6057 on the
// tighter axis), so the sidecar pad of 103.6 world ≈ 24 PNG px. PICK_PX=6 only
// out-grows that floor below zoom ≈ 0.248.
assert.equal(PICK_PX, 6);

// Zoom 1 and zoomed-in views keep the sidecar pad exactly — same behaviour as
// before this change.
assert.equal(pickPadWorldForZoom(parallelCluster, 1), 103.6);
assert.equal(pickPadWorldForZoom(parallelCluster, 4), 103.6);

// Between the 0.248 crossover and the 0.2 floor the pad grows to keep the
// strip ≥6 screen px wide.
const pad022 = pickPadWorldForZoom(parallelCluster, 0.22);
assert.ok(Math.abs(pad022 - 116.6633) < 0.01, `pad at zoom 0.22 ≈ 116.66, got ${pad022}`);
assert.ok(pad022 > 103.6, "the pad outgrows the sidecar floor once zoomed past the crossover");

// At and below PICK_PAD_MIN_ZOOM the pad freezes: a wider strip would cost
// more real-entity clicks than it wins line clicks (zero-area entities always
// outrank non-zero-area ones in the area-first sort).
assert.equal(PICK_PAD_MIN_ZOOM, 0.2);
const pad02 = pickPadWorldForZoom(parallelCluster, PICK_PAD_MIN_ZOOM);
assert.ok(Math.abs(pad02 - 128.3296) < 0.01, `pad at the floor ≈ 128.33, got ${pad02}`);
const pad01 = pickPadWorldForZoom(parallelCluster, 0.1);
assert.equal(pad01, pad02, "zooming past the floor must not widen the pad further");
assert.equal(
  pickPadWorldForZoom(parallelCluster, 0.001),
  pad02,
  "an extreme zoom-out stays clamped instead of swallowing the whole sheet",
);

// Broken zoom values (0 / NaN / negative) fall back to zoom 1, never to a
// zero or infinite pad.
assert.equal(pickPadWorldForZoom(parallelCluster, 0), 103.6);
assert.equal(pickPadWorldForZoom(parallelCluster, Number.NaN), 103.6);
assert.equal(pickPadWorldForZoom(parallelCluster, -3), 103.6);

// queryPoint without the pad argument keeps the sidecar pad (regression pin).
assert.equal(
  queryPoint(indexWith([axis]), -136587.8, 41345.4 + 104.0, pad01)?.object_id,
  axis.object_id,
  "the grown pad must reach entities the sidecar pad missed",
);

// Inside the grown pad the distance tie-break still hands the click to the
// nearest line — the wider strip must not resurrect the lexicographic bug.
assert.equal(
  queryPoint(parallelCluster, -136587.8, 41345.4, pad01)?.object_id,
  axis.object_id,
  "dead-on click keeps picking the axis with the grown pad",
);
assert.equal(
  queryPoint(parallelCluster, -136587.8, 41255.4, pad01)?.object_id,
  neighbourBelow.object_id,
  "a click nearer a neighbour keeps picking that neighbour with the grown pad",
);

console.log("hitQuery.test.mjs passed");
