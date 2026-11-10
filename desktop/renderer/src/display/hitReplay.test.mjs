/**
 * Replays real presenter hit indexes through the production pick path.
 *
 * hitQuery.test.mjs pins the tie-break on hand-written geometry; this one runs
 * the same code over whatever `.hit.json` the presenter last wrote, which is
 * where the axis-pick bug actually showed up. Those caches live under
 * `.runtime/` and are gitignored, so the test skips when the machine has none
 * rather than failing a clean checkout.
 *
 * The cache carries no layer, so an axis line and a table rule look identical
 * in it. fixtures/structure-main-axis-handles.json names the AXIS-layer
 * handles; without it the axis assertions below would silently be measuring
 * the title block instead.
 */
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { isLineBox, pickPadWorldForZoom, queryPoint } from "./hitQuery.ts";
import { activeObjectFromHit } from "./pickPayload.ts";

const CACHE_ROOT = fileURLToPath(new URL("../../../../.runtime/desktop-cache", import.meta.url));
const AXIS_FIXTURE = fileURLToPath(new URL("../../../fixtures/structure-main-axis-handles.json", import.meta.url));

function findHitIndexes(dir, found = []) {
  let entries;
  try {
    entries = readdirSync(dir);
  } catch {
    return found;
  }
  for (const name of entries) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) findHitIndexes(path, found);
    else if (name.endsWith(".hit.json")) found.push(path);
  }
  return found;
}

const indexPaths = findHitIndexes(CACHE_ROOT);
if (indexPaths.length === 0) {
  console.log("hitReplay.test.mjs skipped (no .hit.json under .runtime/desktop-cache)");
  process.exit(0);
}

const axisHandlesByDrawing = JSON.parse(readFileSync(AXIS_FIXTURE, "utf8")).drawings;

/**
 * The frame handle, whichever way the cache spells the drawing.
 *
 * The compiler renamed every sheet from `frame-standard_rect_frame-170A6` to
 * `170A6`, and caches written either side of that sit next to each other under
 * `.runtime/`. Matching the fixture on the literal id would find no handles for
 * half of them and skip the axis assertions without failing, which reads as a
 * pass.
 */
const frameHandle = (drawingId) => String(drawingId ?? "").replace(/^frame-standard_rect_frame-/, "");

// Lines rank alike at zero, the way queryPoint ranks them. Deciding that here
// with a second copy of the rule is how axis 9 of 25D9A stayed out of this
// replay: 7e-12 off vertical, so an exact `area === 0` read it as a shape and
// never probed the one axis on that sheet a click could not reach.
const bboxArea = (box) => (isLineBox(box) ? 0 : Math.max(0, box[2] - box[0]) * Math.max(0, box[3] - box[1]));
const bboxLength = (box) => Math.max(box[2] - box[0], box[3] - box[1]);
const bboxDistance = (box, x, y) =>
  Math.hypot(Math.max(box[0] - x, 0, x - box[2]), Math.max(box[1] - y, 0, y - box[3]));
const isHorizontal = (entity) =>
  entity.bbox[2] - entity.bbox[0] >= entity.bbox[3] - entity.bbox[1];
/** The one coordinate a straight axis line lives at. */
const axisCoord = (entity) =>
  Math.abs(entity.bbox[3] - entity.bbox[1]) < 1e-9 ? entity.bbox[1] : entity.bbox[0];

/**
 * The smallest gap between two parallel axis lines on the sheet — one grid bay.
 *
 * The unit to state a pick error in. These sheets are drawn at scale inside an
 * A0 frame, so the drawing's own world units say nothing about how far off a
 * point is; a bay does.
 *
 * Gaps no wider than the pick pad are not bays: the sheet redraws each axis
 * several times at coordinates that differ in the seventh decimal, and taking
 * one of those as the bay width would report a click as millions of bays off.
 */
function narrowestBay(lines, pad) {
  let narrowest = Infinity;
  for (const orientation of [true, false]) {
    const coords = [
      ...new Set(lines.filter((line) => isHorizontal(line) === orientation).map(axisCoord)),
    ].sort((a, b) => a - b);
    for (let i = 1; i < coords.length; i += 1) {
      const gap = coords[i] - coords[i - 1];
      if (gap > pad) narrowest = Math.min(narrowest, gap);
    }
  }
  return Number.isFinite(narrowest) ? narrowest : 0;
}

/**
 * queryPoint as it sorted before the distance tie-break landed: area, then
 * object_id. Kept here so the replay reports what the fix is worth on this
 * sheet instead of only asserting the current code agrees with itself.
 */
function queryPointByIdOnly(index, x, y, pad) {
  let best = null;
  let bestArea = Number.POSITIVE_INFINITY;
  let bestId = "";
  for (const entity of index.entities) {
    const box = entity?.bbox;
    if (!box || box.length !== 4) continue;
    if (!(x >= box[0] - pad && x <= box[2] + pad && y >= box[1] - pad && y <= box[3] + pad)) continue;
    const area = bboxArea(box);
    if (area < bestArea || (area === bestArea && entity.object_id < bestId)) {
      best = entity;
      bestArea = area;
      bestId = entity.object_id;
    }
  }
  return best;
}

function zeroAreaLines(entities) {
  return entities.filter(
    (entity) => entity.bbox?.length === 4 && bboxArea(entity.bbox) === 0 && bboxLength(entity.bbox) > 0,
  );
}

/** Three clicks along the line itself, avoiding the endpoints. */
function onLineProbes(line) {
  const [xmin, ymin, xmax, ymax] = line.bbox;
  return [0.25, 0.5, 0.75].map((t) => ({
    x: xmin + (xmax - xmin) * t,
    y: ymin + (ymax - ymin) * t,
  }));
}

/**
 * A click that misses the line, offset perpendicular to it. Nudging a vertical
 * line along its own y keeps the click inside the bbox and tests nothing.
 */
function offsetProbe(line, offset) {
  const [xmin, ymin, xmax, ymax] = line.bbox;
  return {
    x: (xmin + xmax) / 2 + (isHorizontal(line) ? 0 : offset),
    y: (ymin + ymax) / 2 + (isHorizontal(line) ? offset : 0),
  };
}

/**
 * What counts as picking "the line under the cursor".
 *
 * The sheet redraws each axis several times (four LINEs share x=39466.58 on
 * 170A6), and a perpendicular axis crossing the target sits under the cursor
 * just as exactly. Neither can be told apart by distance, so both are accepted.
 * What must never win is a *parallel* line at a different coordinate — that is
 * the neighbour-theft the distance tie-break exists to stop.
 */
function pickedTheLineUnderCursor(hit, target, x, y) {
  if (!hit?.bbox || bboxArea(hit.bbox) !== 0) return false;
  if (bboxDistance(hit.bbox, x, y) !== 0) return false;
  if (isHorizontal(hit) !== isHorizontal(target)) return true;
  return Math.abs(axisCoord(hit) - axisCoord(target)) < 1e-9;
}

let axisProbesRun = 0;
let payloadsBuilt = 0;
let payloadsPastABay = 0;
const uncovered = [];

for (const path of indexPaths) {
  const index = JSON.parse(readFileSync(path, "utf8"));
  const label = index.drawing_id;
  const sidecarPad = pickPadWorldForZoom(index, 1);
  const grownPad = pickPadWorldForZoom(index, 0.05);

  // ── 1. Axis clicks are not stolen by a parallel neighbour ─────────────────
  // A sheet the fixture does not know contributes no axis probe, and every
  // assertion below it passes over an empty list. Collect those and fail at the
  // end rather than reporting a pass that measured three sheets out of six.
  if (!Object.hasOwn(axisHandlesByDrawing, frameHandle(label))) uncovered.push(frameHandle(label));
  const axisHandles = new Set(axisHandlesByDrawing[frameHandle(label)] ?? []);
  const axisLines = zeroAreaLines(index.entities.filter((entity) => axisHandles.has(entity.handle)));

  for (const pad of [sidecarPad, grownPad]) {
    // Only lines with a different-coordinate parallel neighbour inside the pad
    // exercise the tie-break; the rest have nothing to be confused with.
    const contested = axisLines.filter((line) => {
      const coord = axisCoord(line);
      return axisLines.some(
        (other) =>
          isHorizontal(other) === isHorizontal(line)
          && Math.abs(axisCoord(other) - coord) > 1e-9
          && Math.abs(axisCoord(other) - coord) <= pad,
      );
    });
    if (contested.length === 0) continue;

    let current = 0;
    let byIdOnly = 0;
    let total = 0;
    for (const line of contested) {
      for (const probe of onLineProbes(line)) {
        total += 1;
        if (pickedTheLineUnderCursor(queryPoint(index, probe.x, probe.y, pad), line, probe.x, probe.y)) {
          current += 1;
        }
        if (pickedTheLineUnderCursor(queryPointByIdOnly(index, probe.x, probe.y, pad), line, probe.x, probe.y)) {
          byIdOnly += 1;
        }
      }
    }
    axisProbesRun += total;
    assert.equal(
      current,
      total,
      `${label} @pad ${pad.toFixed(3)}: a click on an axis must not go to a parallel neighbour (${current}/${total})`,
    );
    console.log(
      `  ${label} @pad ${pad.toFixed(3)}: ${contested.length} contested axis lines,`
      + ` on-axis ${current}/${total} (id-only tie-break would be ${byIdOnly}/${total})`,
    );
  }

  // ── 2. Zooming out keeps a hairline axis clickable ────────────────────────
  // Only lines with no other zero-area entity nearby measure the pad width;
  // anywhere else the answer is "a different line was closer", which is right.
  const offset = (sidecarPad + grownPad) / 2;
  const allLines = zeroAreaLines(index.entities);
  const isolatedAmong = (lines) =>
    lines
      .slice()
      .sort((a, b) => bboxLength(b.bbox) - bboxLength(a.bbox))
      .filter((line) => {
        const { x, y } = offsetProbe(line, offset);
        return !allLines.some(
          (other) =>
            other.object_id !== line.object_id
            && x >= other.bbox[0] - grownPad && x <= other.bbox[2] + grownPad
            && y >= other.bbox[1] - grownPad && y <= other.bbox[3] + grownPad,
        );
      })
      .slice(0, 5);

  // Axis lines are the case that matters, but on a densely gridded sheet every
  // one of them has a neighbour inside the grown pad. Falling back to any
  // isolated line keeps the pad-width check alive instead of skipping it.
  const axisIsolated = isolatedAmong(axisLines);
  const isolated = axisIsolated.length > 0 ? axisIsolated : isolatedAmong(allLines);
  const isolatedKind = axisIsolated.length > 0 ? "axis" : "any";

  if (grownPad > sidecarPad && isolated.length > 0) {
    let recovered = 0;
    for (const line of isolated) {
      const { x, y } = offsetProbe(line, offset);
      const missed = queryPoint(index, x, y, sidecarPad)?.object_id !== line.object_id;
      assert.equal(
        queryPoint(index, x, y, grownPad)?.object_id,
        line.object_id,
        `${label}: a click ${offset.toFixed(3)} world off isolated line ${line.handle} must hit it once the pad grows`,
      );
      if (missed) recovered += 1;
    }
    console.log(
      `  ${label}: hairline pad ${sidecarPad.toFixed(3)}→${grownPad.toFixed(3)}`
      + ` recovered ${recovered}/${isolated.length} isolated lines (${isolatedKind})`,
    );
  }

  // ── 3. The payload states where the click landed ──────────────────────────
  // Nobody clicks an axis at its midpoint, so the bbox centre the backend falls
  // back to is a point on the line the user never pointed at. Measured against
  // this sheet's own grid spacing, that fallback lands whole bays away, which
  // is how grid adoption ends up naming the wrong intersection.
  const bay = narrowestBay(axisLines, sidecarPad);
  let worstCentreError = 0;
  for (const line of axisLines) {
    for (const probe of onLineProbes(line)) {
      const hit = queryPoint(index, probe.x, probe.y, sidecarPad);
      if (hit?.object_id !== line.object_id) continue;
      const active = activeObjectFromHit(hit, {
        drawing_id: label,
        region_id: index.region_id,
        point: [probe.x, probe.y],
      });
      assert.deepEqual(
        active.point,
        [probe.x, probe.y],
        `${label}: the pick payload for ${line.handle} lost the click point`,
      );
      assert.equal(active.handle, line.handle);
      assert.equal(active.drawing_id, label);
      assert.deepEqual(active.bbox, line.bbox);
      payloadsBuilt += 1;
      const error = Math.hypot(
        (line.bbox[0] + line.bbox[2]) / 2 - probe.x,
        (line.bbox[1] + line.bbox[3]) / 2 - probe.y,
      );
      worstCentreError = Math.max(worstCentreError, error);
      if (bay && error > bay) payloadsPastABay += 1;
    }
  }
  if (worstCentreError > 0 && bay) {
    console.log(
      `  ${label}: narrowest grid bay ${bay.toFixed(1)} world;`
      + ` the bbox centre misplaces a click by up to ${worstCentreError.toFixed(1)}`
      + ` (${(worstCentreError / bay).toFixed(1)} bays)`,
    );
  }

  // ── 4. Non-axis entities did not regress when the tie-break changed ───────
  for (const kind of ["text", "fill", "dimension"]) {
    const sample = index.entities.filter(
      (entity) => entity.kind === kind && entity.bbox?.length === 4 && bboxArea(entity.bbox) > 0,
    );
    if (sample.length === 0) continue;
    let current = 0;
    let byIdOnly = 0;
    for (const entity of sample) {
      const x = (entity.bbox[0] + entity.bbox[2]) / 2;
      const y = (entity.bbox[1] + entity.bbox[3]) / 2;
      if (queryPoint(index, x, y, sidecarPad)?.object_id === entity.object_id) current += 1;
      if (queryPointByIdOnly(index, x, y, sidecarPad)?.object_id === entity.object_id) byIdOnly += 1;
    }
    assert.ok(
      current >= byIdOnly,
      `${label}: ${kind} clicks regressed against the id-only tie-break (${current} < ${byIdOnly})`,
    );
    console.log(`  ${label}: ${kind} centre clicks ${current}/${sample.length} (id-only ${byIdOnly}/${sample.length})`);
  }
}

assert.equal(
  uncovered.join(", "), "",
  `cached sheet(s) the axis fixture does not cover: ${uncovered.join(", ")}.`
  + " Their axis assertions ran over an empty list and said nothing. Add their"
  + " AXIS-layer handles to desktop/fixtures/structure-main-axis-handles.json,"
  + " or drop the cache.",
);
assert.ok(axisProbesRun > 0, "no AXIS-layer line was replayed — check fixtures/structure-main-axis-handles.json");
assert.ok(payloadsBuilt > 0, "no axis pick payload was built");
assert.ok(
  payloadsPastABay > 0,
  "every replayed axis click sat within one grid bay of its bbox centre — this "
  + "cache cannot show why the payload has to carry the click point",
);
console.log(
  `hitReplay.test.mjs passed over ${indexPaths.length} cached hit index(es), ${axisProbesRun} axis probes,`
  + ` ${payloadsBuilt} pick payloads (${payloadsPastABay} clicks the bbox centre would misplace`
  + " by more than a grid bay)",
);
