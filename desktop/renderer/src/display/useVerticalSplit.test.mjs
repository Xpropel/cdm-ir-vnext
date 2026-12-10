import assert from "node:assert/strict";
import test from "node:test";
import { clampSplitRatio } from "./useVerticalSplit.ts";

test("clampSplitRatio respects top and bottom min heights", () => {
  // available=500, minTop=72 (0.144), minBottom=96 (max top=404 -> 0.808)
  assert.equal(clampSplitRatio(0.01, 500, 72, 96), 72 / 500);
  assert.equal(clampSplitRatio(0.99, 500, 72, 96), 404 / 500);
  assert.equal(clampSplitRatio(0.5, 500, 72, 96), 0.5);
});

test("clampSplitRatio handles tight containers and non-finite inputs", () => {
  assert.equal(clampSplitRatio(Number.NaN, 500, 72, 96), 0.4);
  assert.equal(clampSplitRatio(0.5, 100, 72, 96), 72 / (72 + 96));
  assert.equal(clampSplitRatio(0.02, 0, 72, 96), 0.15);
  assert.equal(clampSplitRatio(0.98, 0, 72, 96), 0.85);
});
