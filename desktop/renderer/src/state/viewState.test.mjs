import assert from "node:assert/strict";
import {
  bootstrapSheetView,
  canClosePane,
  canSplitPanes,
  createPaneId,
  defaultSheetView,
  layoutPresetFromCount,
  lowestPaneId,
  neighborPaneId,
  paneGridLayout,
  restoredSessionView,
  sessionRegionId,
} from "./viewState.ts";

assert.deepEqual(
  defaultSheetView("sheet", "region-default"),
  { kind: "sheet", regionId: null },
);

assert.deepEqual(
  defaultSheetView("unavailable", "region-default"),
  { kind: "sheet", regionId: null },
);

assert.deepEqual(
  defaultSheetView("working_set", "region-default"),
  { kind: "working_set", regionId: "region-default" },
);

assert.deepEqual(
  bootstrapSheetView("working_set", "region-default", "region-last", [
    { region_id: "region-default" },
    { region_id: "region-last" },
  ]),
  { kind: "working_set", regionId: "region-last" },
);

assert.deepEqual(
  bootstrapSheetView("working_set", "region-default", "region-missing", [
    { region_id: "region-default" },
  ]),
  { kind: "working_set", regionId: "region-default" },
);

assert.deepEqual(
  bootstrapSheetView("working_set", "region-default", "region-last", [
    { region_id: "region-default" },
    { region_id: "region-last" },
  ], false),
  { kind: "working_set", regionId: "region-default" },
  "stale drawing fallback must ignore same-named last region",
);

assert.deepEqual(
  bootstrapSheetView("sheet", null, "region-last", [
    { region_id: "region-last" },
  ], false),
  { kind: "sheet", regionId: null },
  "stale project fallback must ignore same-named last region",
);

assert.deepEqual(
  bootstrapSheetView("sheet", null, "region-last", [
    { region_id: "region-last" },
  ]),
  { kind: "working_set", regionId: "region-last" },
);

assert.deepEqual(
  restoredSessionView(null, [{ region_id: "region-history" }]),
  { kind: "sheet", regionId: null },
);

assert.deepEqual(
  restoredSessionView("region-history", [{ region_id: "region-history" }]),
  { kind: "working_set", regionId: "region-history" },
);

assert.deepEqual(
  restoredSessionView("84194", []),
  { kind: "sheet", regionId: null },
  "a drawing id stored as the session region (sheet without working sets) opens the full sheet",
);

assert.deepEqual(
  restoredSessionView("region-gone", [{ region_id: "region-history" }]),
  { kind: "sheet", regionId: null },
  "an unknown working set falls back to the full sheet instead of a 404 render",
);

assert.equal(sessionRegionId("sheet", null), null);
assert.equal(sessionRegionId("sheet", "region-last"), null, "full-sheet views carry no region");
assert.equal(sessionRegionId("working_set", "region-last"), "region-last");
assert.equal(sessionRegionId("working_set", ""), null);

assert.equal(createPaneId([]), "pane-1");
assert.equal(createPaneId(["pane-1"]), "pane-2");
assert.equal(createPaneId(["pane-1", "pane-3"]), "pane-2");
assert.equal(paneGridLayout(1), "single");
assert.equal(paneGridLayout(2), "split-2");
assert.equal(paneGridLayout(3), "grid-2x2");
assert.equal(paneGridLayout(4), "grid-2x2");
assert.equal(canSplitPanes(1), true);
assert.equal(canSplitPanes(4), false);
assert.equal(canClosePane(1), false);
assert.equal(canClosePane(2), true);
assert.equal(neighborPaneId(["pane-1", "pane-2"], "pane-2"), "pane-1");
assert.equal(neighborPaneId(["pane-1", "pane-2"], "pane-1"), "pane-2");
assert.equal(neighborPaneId(["pane-2", "pane-4", "pane-1"], "pane-2"), "pane-1");
assert.equal(lowestPaneId(["pane-4", "pane-2"]), "pane-2");
assert.equal(layoutPresetFromCount(1), 1);
assert.equal(layoutPresetFromCount(2), 2);
assert.equal(layoutPresetFromCount(3), 3);
assert.equal(layoutPresetFromCount(4), 4);
