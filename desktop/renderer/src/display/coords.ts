export type WrapRect = { left: number; top: number };
export type ViewportLike = { zoom: number; pan_x: number; pan_y: number };
export type ViewXyxy = readonly [number, number, number, number];
export type PixelSize = readonly [number, number];
export type WorldPoint = { x: number; y: number };
export type DisplayRotation = 0 | 90 | 180 | 270;

export function normalizeRotation(value: number): DisplayRotation {
  const deg = ((Math.round(value / 90) * 90) % 360 + 360) % 360;
  return deg as DisplayRotation;
}

export function initialRotationForPixels(width: number, height: number): DisplayRotation {
  return height > width ? 90 : 0;
}

export function displayedPixelSize(pixelSize: PixelSize, rotation: DisplayRotation): PixelSize {
  return rotation % 180 === 0 ? [pixelSize[0], pixelSize[1]] : [pixelSize[1], pixelSize[0]];
}

function rotateCss(x: number, y: number, deg: DisplayRotation): WorldPoint {
  switch (deg) {
    case 90:
      return { x: -y, y: x };
    case 180:
      return { x: -x, y: -y };
    case 270:
      return { x: y, y: -x };
    default:
      return { x, y };
  }
}

export function pngToDisplayed(
  png: WorldPoint,
  pixelSize: PixelSize,
  rotation: DisplayRotation,
): WorldPoint {
  if (rotation === 0) return png;
  const [width, height] = pixelSize;
  const [dispW, dispH] = displayedPixelSize(pixelSize, rotation);
  const rel = rotateCss(png.x - width / 2, png.y - height / 2, rotation);
  return { x: rel.x + dispW / 2, y: rel.y + dispH / 2 };
}

export function displayedToPng(
  local: WorldPoint,
  pixelSize: PixelSize,
  rotation: DisplayRotation,
): WorldPoint {
  if (rotation === 0) return local;
  const [width, height] = pixelSize;
  const [dispW, dispH] = displayedPixelSize(pixelSize, rotation);
  const rel = rotateCss(local.x - dispW / 2, local.y - dispH / 2, normalizeRotation(-rotation));
  return { x: rel.x + width / 2, y: rel.y + height / 2 };
}

export function clientToPng(
  clientX: number,
  clientY: number,
  wrap: WrapRect,
  viewport: ViewportLike,
  pixelSize: PixelSize = [1, 1],
  rotation: DisplayRotation = 0,
): WorldPoint {
  const localX = clientX - wrap.left;
  const localY = clientY - wrap.top;
  const displayed = {
    x: (localX - viewport.pan_x) / viewport.zoom,
    y: (localY - viewport.pan_y) / viewport.zoom,
  };
  return displayedToPng(displayed, pixelSize, rotation);
}

export function pngInBounds(png: WorldPoint, pixelSize: PixelSize): boolean {
  const [width, height] = pixelSize;
  return png.x >= 0 && png.x < width && png.y >= 0 && png.y < height;
}

export function pngToWorld(pngX: number, pngY: number, view: ViewXyxy, pixelSize: PixelSize): WorldPoint {
  const [xmin, ymin, xmax, ymax] = view;
  const [width, height] = pixelSize;
  const u = Math.abs(width) < 1e-15 ? 0 : pngX / width;
  const v = Math.abs(height) < 1e-15 ? 0 : pngY / height;
  return {
    x: xmin + u * (xmax - xmin),
    y: ymax - v * (ymax - ymin),
  };
}

export function worldToPng(worldX: number, worldY: number, view: ViewXyxy, pixelSize: PixelSize): WorldPoint {
  const [xmin, ymin, xmax, ymax] = view;
  const [width, height] = pixelSize;
  const spanX = xmax - xmin;
  const spanY = ymax - ymin;
  const u = Math.abs(spanX) < 1e-15 ? 0 : (worldX - xmin) / spanX;
  const v = Math.abs(spanY) < 1e-15 ? 0 : (ymax - worldY) / spanY;
  return { x: u * width, y: v * height };
}

export function clientToWorld(
  clientX: number,
  clientY: number,
  wrap: WrapRect,
  viewport: ViewportLike,
  view: ViewXyxy,
  pixelSize: PixelSize,
  rotation: DisplayRotation = 0,
): WorldPoint | null {
  const png = clientToPng(clientX, clientY, wrap, viewport, pixelSize, rotation);
  if (!pngInBounds(png, pixelSize)) return null;
  return pngToWorld(png.x, png.y, view, pixelSize);
}

export function clampPng(png: WorldPoint, pixelSize: PixelSize): WorldPoint {
  const [width, height] = pixelSize;
  const maxX = Math.max(width - 1e-9, 0);
  const maxY = Math.max(height - 1e-9, 0);
  return {
    x: Math.min(Math.max(png.x, 0), maxX),
    y: Math.min(Math.max(png.y, 0), maxY),
  };
}

export function clientToWorldClamped(
  clientX: number,
  clientY: number,
  wrap: WrapRect,
  viewport: ViewportLike,
  view: ViewXyxy,
  pixelSize: PixelSize,
  rotation: DisplayRotation = 0,
): WorldPoint | null {
  if (pixelSize[0] <= 0 || pixelSize[1] <= 0) return null;
  const png = clampPng(clientToPng(clientX, clientY, wrap, viewport, pixelSize, rotation), pixelSize);
  return pngToWorld(png.x, png.y, view, pixelSize);
}

export function worldToLocal(
  worldX: number,
  worldY: number,
  viewport: ViewportLike,
  view: ViewXyxy,
  pixelSize: PixelSize,
  rotation: DisplayRotation = 0,
): WorldPoint {
  const png = worldToPng(worldX, worldY, view, pixelSize);
  const displayed = pngToDisplayed(png, pixelSize, rotation);
  return {
    x: displayed.x * viewport.zoom + viewport.pan_x,
    y: displayed.y * viewport.zoom + viewport.pan_y,
  };
}

export function clampWorldBox(
  a: WorldPoint,
  b: WorldPoint,
): { xmin: number; ymin: number; xmax: number; ymax: number } {
  return {
    xmin: Math.min(a.x, b.x),
    ymin: Math.min(a.y, b.y),
    xmax: Math.max(a.x, b.x),
    ymax: Math.max(a.y, b.y),
  };
}

function assertNear(actual: number, expected: number, label: string): void {
  if (Math.abs(actual - expected) >= 1e-6) {
    throw new Error(`${label} exceeded 1e-6 (${actual} vs ${expected})`);
  }
}

export function verifyCoordContract(): void {
  const wrap = { left: 0, top: 0 };
  const viewport = { zoom: 0.5, pan_x: 10, pan_y: 20 };
  const view: ViewXyxy = [0, 0, 20, 10];
  const pixels: PixelSize = [200, 100];
  const world = { x: 10, y: 5 };
  const local = worldToLocal(world.x, world.y, viewport, view, pixels);
  const back = clientToWorld(wrap.left + local.x, wrap.top + local.y, wrap, viewport, view, pixels);
  if (!back || Math.abs(back.x - world.x) >= 1e-6 || Math.abs(back.y - world.y) >= 1e-6) {
    throw new Error("coords contract round-trip exceeded 1e-6");
  }

  const rotations: DisplayRotation[] = [0, 90, 180, 270];
  for (const rotation of rotations) {
    const screen = worldToLocal(world.x, world.y, viewport, view, pixels, rotation);
    const again = clientToWorld(
      wrap.left + screen.x,
      wrap.top + screen.y,
      wrap,
      viewport,
      view,
      pixels,
      rotation,
    );
    if (!again) throw new Error(`rotation ${rotation} mapped the sheet center off the PNG`);
    assertNear(again.x, world.x, `rotation ${rotation} world.x`);
    assertNear(again.y, world.y, `rotation ${rotation} world.y`);
  }

  const first = clientToWorldClamped(15, 25, wrap, viewport, view, pixels, 90);
  const second = clientToWorldClamped(40, 70, wrap, viewport, view, pixels, 90);
  if (!first || !second) throw new Error("box-select corners missing after 90°");
  const box = clampWorldBox(first, second);
  if (box.xmax <= box.xmin || box.ymax <= box.ymin) {
    throw new Error("box-select collapsed after 90°");
  }

  const cursor = worldToLocal(world.x, world.y, viewport, view, pixels, 90);
  const nextZoom = viewport.zoom * 2;
  const scale = nextZoom / viewport.zoom;
  const zoomed = {
    zoom: nextZoom,
    pan_x: cursor.x - (cursor.x - viewport.pan_x) * scale,
    pan_y: cursor.y - (cursor.y - viewport.pan_y) * scale,
  };
  const afterZoom = clientToWorld(
    wrap.left + cursor.x,
    wrap.top + cursor.y,
    wrap,
    zoomed,
    view,
    pixels,
    90,
  );
  if (!afterZoom) throw new Error("wheel-zoom after 90° lost the world point");
  assertNear(afterZoom.x, world.x, "wheel-zoom 90° world.x");
  assertNear(afterZoom.y, world.y, "wheel-zoom 90° world.y");

  if (initialRotationForPixels(200, 100) !== 0) throw new Error("landscape must start at 0°");
  if (initialRotationForPixels(100, 200) !== 90) throw new Error("portrait must start at 90°");
}
