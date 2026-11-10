import assert from "node:assert/strict";
import {
  chooseFocusViewport,
  clientToWorld,
  containZoom,
  displayedPixelSize,
  drawerFreeRect,
  inflateRect,
  pngToDisplayed,
  verifyCoordContract,
  viewportForWorldBox,
  worldBoxToDisplayedRect,
  worldBoxToLocalRect,
  worldToPng,
} from "./coords.ts";

function near(actual, expected, label, tolerance = 1e-6) {
  assert.ok(
    Math.abs(actual - expected) <= tolerance,
    `${label}: ${actual} vs ${expected} (tolerance ${tolerance})`,
  );
}

// Numbers lifted from .runtime/desktop-cache/official-structure/6D8D4/sheet@96.hit.json
// (presenter_cache, aligned). 6B8DC is the 筏板 C35/600mm note line the spec's
// acceptance scenario frames.
const VIEW = [44518.216973, 148906.851128, 45707.216973, 149747.851128];
const PIXELS = [4862, 3439];
const NOTE_6B8DC = [45277.46950441073, 149649.81377979647, 45348.22827394673, 149656.83349899648];
const ROTATIONS = [0, 90, 180, 270];
const centre = (box) => ({ x: (box[0] + box[2]) / 2, y: (box[1] + box[3]) / 2 });

verifyCoordContract();

// Rotation 0 is plain worldToPng with y flipped: the box's top edge is its ymax.
{
  const rect = worldBoxToDisplayedRect(NOTE_6B8DC, VIEW, PIXELS, 0);
  const topLeft = worldToPng(NOTE_6B8DC[0], NOTE_6B8DC[3], VIEW, PIXELS);
  const bottomRight = worldToPng(NOTE_6B8DC[2], NOTE_6B8DC[1], VIEW, PIXELS);
  near(rect.left, topLeft.x, "rot0 left");
  near(rect.top, topLeft.y, "rot0 top");
  near(rect.width, bottomRight.x - topLeft.x, "rot0 width");
  near(rect.height, bottomRight.y - topLeft.y, "rot0 height");
  // About 289 × 29 PNG px: at a full-sheet zoom of ~0.2 that is ~6 px tall on
  // screen, which is why marks get a minimum on-screen size.
  near(rect.width, 289.3, "6B8DC png width", 0.5);
  near(rect.height, 28.7, "6B8DC png height", 0.5);
}

// Every rotation: the rect is the box's rotated footprint (sides swap at
// 90/270) and its centre maps back to the box centre through the same inverse
// the pick path uses.
{
  const base = worldBoxToDisplayedRect(NOTE_6B8DC, VIEW, PIXELS, 0);
  const world = centre(NOTE_6B8DC);
  for (const rotation of ROTATIONS) {
    const rect = worldBoxToDisplayedRect(NOTE_6B8DC, VIEW, PIXELS, rotation);
    const swapped = rotation % 180 !== 0;
    near(rect.width, swapped ? base.height : base.width, `rot${rotation} width`);
    near(rect.height, swapped ? base.width : base.height, `rot${rotation} height`);
    const [dispW, dispH] = displayedPixelSize(PIXELS, rotation);
    assert.ok(rect.left >= 0 && rect.left + rect.width <= dispW, `rot${rotation} rect inside sheet width`);
    assert.ok(rect.top >= 0 && rect.top + rect.height <= dispH, `rot${rotation} rect inside sheet height`);
    const mid = pngToDisplayed(worldToPng(world.x, world.y, VIEW, PIXELS), PIXELS, rotation);
    near(rect.left + rect.width / 2, mid.x, `rot${rotation} centre x`);
    near(rect.top + rect.height / 2, mid.y, `rot${rotation} centre y`);
    const back = clientToWorld(
      rect.left + rect.width / 2,
      rect.top + rect.height / 2,
      { left: 0, top: 0 },
      { zoom: 1, pan_x: 0, pan_y: 0 },
      VIEW,
      PIXELS,
      rotation,
    );
    assert.ok(back, `rot${rotation} centre stays on the sheet`);
    near(back.x, world.x, `rot${rotation} round-trip x`, 1e-6);
    near(back.y, world.y, `rot${rotation} round-trip y`, 1e-6);
  }
}

// Local rect = displayed rect × zoom + pan, at any rotation.
{
  const viewport = { zoom: 0.18, pan_x: -40, pan_y: 25 };
  for (const rotation of ROTATIONS) {
    const shown = worldBoxToDisplayedRect(NOTE_6B8DC, VIEW, PIXELS, rotation);
    const local = worldBoxToLocalRect(NOTE_6B8DC, viewport, VIEW, PIXELS, rotation);
    near(local.left, shown.left * 0.18 - 40, `rot${rotation} local left`);
    near(local.top, shown.top * 0.18 + 25, `rot${rotation} local top`);
    near(local.width, shown.width * 0.18, `rot${rotation} local width`);
    near(local.height, shown.height * 0.18, `rot${rotation} local height`);
  }
}

// inflateRect pads, then enforces the minimum around the same centre.
{
  const grown = inflateRect({ left: 100, top: 50, width: 58, height: 5.7 }, 3, 12);
  near(grown.width, 64, "padded width");
  near(grown.height, 12, "min height wins over padding");
  near(grown.left + grown.width / 2, 129, "centre x kept");
  near(grown.top + grown.height / 2, 52.85, "centre y kept");
}

// Focus fit: the box lands centred in the drawer-free area with the margin
// respected, for every rotation, and the click inverse agrees.
{
  // Canvas 1400×800 with the right drawer covering x ≥ 1000 and the left
  // drawer covering x < 300: the safe area is what is left between them.
  const safe = { left: 300, top: 48, width: 700, height: 752 };
  const focus = [45200.0, 149600.0, 45420.0, 149700.0]; // spec §3 focus_bbox
  for (const rotation of ROTATIONS) {
    const viewport = viewportForWorldBox(focus, VIEW, PIXELS, rotation, safe, { marginPx: 24, maxZoom: 20 });
    assert.ok(viewport, `rot${rotation} focus viewport`);
    const local = worldBoxToLocalRect(focus, viewport, VIEW, PIXELS, rotation);
    near(local.left + local.width / 2, safe.left + safe.width / 2, `rot${rotation} focus centred x`, 1e-6);
    near(local.top + local.height / 2, safe.top + safe.height / 2, `rot${rotation} focus centred y`, 1e-6);
    assert.ok(local.width <= safe.width - 48 + 1e-6, `rot${rotation} margin kept horizontally`);
    assert.ok(local.height <= safe.height - 48 + 1e-6, `rot${rotation} margin kept vertically`);
    const fitsOneSide =
      Math.abs(local.width - (safe.width - 48)) < 1e-6 || Math.abs(local.height - (safe.height - 48)) < 1e-6;
    assert.ok(fitsOneSide, `rot${rotation} the limiting side fills the safe area`);
    const back = clientToWorld(
      safe.left + safe.width / 2,
      safe.top + safe.height / 2,
      { left: 0, top: 0 },
      viewport,
      VIEW,
      PIXELS,
      rotation,
    );
    near(back.x, centre(focus).x, `rot${rotation} safe centre → focus centre x`, 1e-6);
    near(back.y, centre(focus).y, `rot${rotation} safe centre → focus centre y`, 1e-6);
  }
}

// maxZoom caps a tiny box (the bare note line) instead of blowing it up to
// fill the screen; minZoom floors a huge one.
{
  const safe = { left: 0, top: 0, width: 1000, height: 700 };
  const capped = viewportForWorldBox(NOTE_6B8DC, VIEW, PIXELS, 0, safe, { marginPx: 24, maxZoom: 3 });
  assert.equal(capped.zoom, 3);
  const local = worldBoxToLocalRect(NOTE_6B8DC, capped, VIEW, PIXELS, 0);
  near(local.left + local.width / 2, 500, "capped zoom still centres x", 1e-6);
  near(local.top + local.height / 2, 350, "capped zoom still centres y", 1e-6);
  const floored = viewportForWorldBox(VIEW, VIEW, PIXELS, 0, safe, { marginPx: 24, minZoom: 0.5 });
  assert.equal(floored.zoom, 0.5);
}

// minVisibleFraction keeps the drawing around a focus: however small the box,
// zoom stops where a quarter of the sheet's displayed width still spans the
// safe area (for 90/270 that width is the PNG's height).
{
  const safe = { left: 300, top: 48, width: 700, height: 752 };
  const options = { marginPx: 32, maxZoom: 2.5, minVisibleFraction: 0.25 };
  for (const rotation of ROTATIONS) {
    const viewport = viewportForWorldBox(NOTE_6B8DC, VIEW, PIXELS, rotation, safe, options);
    const [shownWidth] = displayedPixelSize(PIXELS, rotation);
    near(safe.width / (shownWidth * viewport.zoom), 0.25, `rot${rotation} a quarter of the sheet width stays visible`, 1e-9);
    assert.ok(viewport.zoom < 2.5, `rot${rotation} the sheet fraction caps before maxZoom`);
    const local = worldBoxToLocalRect(NOTE_6B8DC, viewport, VIEW, PIXELS, rotation);
    near(local.left + local.width / 2, safe.left + safe.width / 2, `rot${rotation} capped focus still centred x`, 1e-6);
    near(local.top + local.height / 2, safe.top + safe.height / 2, `rot${rotation} capped focus still centred y`, 1e-6);
  }
  // A box that already needs more than a quarter of the sheet is fitted as before.
  const whole = viewportForWorldBox(VIEW, VIEW, PIXELS, 0, safe, options);
  const plain = viewportForWorldBox(VIEW, VIEW, PIXELS, 0, safe, { marginPx: 32, maxZoom: 2.5 });
  assert.equal(whole.zoom, plain.zoom);
}

// The drawer-free area: open drawers are cut off the sides (client rects →
// wrap-local), closed or non-overlapping ones are ignored, and a sliver falls
// back to the whole width.
{
  const wrap = { left: 0, top: 48, right: 1440, bottom: 860, width: 1440, height: 812 };
  const chrome = { top: 48, bottom: 56 };
  const leftDrawer = { left: 14.4, top: 58, right: 316.8, bottom: 850, width: 302.4 };
  const rightDrawer = { left: 1065.6, top: 58, right: 1425.6, bottom: 850, width: 360 };
  assert.deepEqual(drawerFreeRect(wrap, null, null, chrome), { left: 0, top: 48, width: 1440, height: 708 });
  const both = drawerFreeRect(wrap, leftDrawer, rightDrawer, chrome);
  near(both.left, 316.8, "left drawer cut");
  near(both.width, 1065.6 - 316.8, "right drawer cut");
  assert.deepEqual(drawerFreeRect(wrap, null, rightDrawer, chrome), { left: 0, top: 48, width: 1065.6, height: 708 });
  const collapsed = { ...rightDrawer, left: 1425.6, width: 0 };
  assert.equal(drawerFreeRect(wrap, null, collapsed, chrome).width, 1440, "a zero-width (closing) drawer covers nothing");
  const elsewhere = { ...rightDrawer, top: 900, bottom: 1000 };
  assert.equal(drawerFreeRect(wrap, null, elsewhere, chrome).width, 1440, "a drawer below the wrap covers nothing");
  const rightPane = { left: 720, top: 48, right: 1440, bottom: 860, width: 720, height: 812 };
  const paneRect = drawerFreeRect(rightPane, leftDrawer, rightDrawer, chrome);
  assert.equal(paneRect.left, 0, "the left drawer does not reach the right-hand pane");
  near(paneRect.width, 1065.6 - 720, "the right drawer still cuts it");
  const narrow = { left: 0, top: 0, right: 700, bottom: 600, width: 700, height: 600 };
  const sliver = drawerFreeRect(narrow, { ...leftDrawer, right: 300 }, { ...rightDrawer, left: 450 }, chrome);
  assert.deepEqual([sliver.left, sliver.width], [0, 700], "under 240 px left: frame against the whole width");
}

// containZoom is fit-to-window for the displayed (rotated) sheet.
near(containZoom(PIXELS, 0, 1440, 812), Math.min(1440 / 4862, 812 / 3439), "landscape contain zoom");
near(containZoom(PIXELS, 90, 1440, 812), Math.min(1440 / 3439, 812 / 4862), "rotated sides swap");

// chooseFocusViewport: the first frame whose keep box lands inside the safe
// area at or above floorZoom wins; the last frame is used regardless.
{
  const safe = { left: 0, top: 48, width: 1066, height: 708 };
  const floorZoom = containZoom(PIXELS, 0, 1440, 812);
  const options = { marginPx: 32, maxZoom: 2.5, minZoom: 0.05, minVisibleFraction: 0.25, floorZoom };
  const note = { frame: NOTE_6B8DC, keep: NOTE_6B8DC };
  const sheet = { frame: VIEW, keep: VIEW };
  const single = chooseFocusViewport([sheet], VIEW, PIXELS, 0, safe, options);
  assert.equal(single.index, 0, "a lone frame is always used");
  assert.ok(single.viewport.zoom < floorZoom, "even below the floor");
  const fallback = chooseFocusViewport([sheet, note], VIEW, PIXELS, 0, safe, options);
  assert.equal(fallback.index, 1, "the whole sheet does not fit 1066 px at fit-to-window zoom: take the next frame");
  const local = worldBoxToLocalRect(NOTE_6B8DC, fallback.viewport, VIEW, PIXELS, 0);
  near(local.left + local.width / 2, safe.left + safe.width / 2, "fallback frame centred x", 1e-6);
  const wide = { left: 0, top: 48, width: 1440, height: 708 };
  const fits = chooseFocusViewport([sheet, note], VIEW, PIXELS, 0, wide, { ...options, floorZoom: 0.15 });
  assert.equal(fits.index, 0, "a frame that fits above the floor wins");
  assert.ok(fits.viewport.zoom >= 0.15);
  const broken = { frame: [Number.NaN, 0, 1, 1], keep: [Number.NaN, 0, 1, 1] };
  assert.equal(chooseFocusViewport([broken, note], VIEW, PIXELS, 0, safe, options).index, 1, "degenerate frames are skipped");
  assert.equal(chooseFocusViewport([], VIEW, PIXELS, 0, safe, options), null);
}

// Degenerate frames and non-finite boxes yield no viewport rather than NaN pan.
assert.equal(viewportForWorldBox(NOTE_6B8DC, VIEW, [0, 0], 0, { left: 0, top: 0, width: 10, height: 10 }), null);
assert.equal(viewportForWorldBox(NOTE_6B8DC, VIEW, PIXELS, 0, { left: 0, top: 0, width: 0, height: 10 }), null);
assert.equal(
  viewportForWorldBox([Number.NaN, 0, 1, 1], VIEW, PIXELS, 0, { left: 0, top: 0, width: 10, height: 10 }),
  null,
);

console.log("coords.test.mjs passed");
