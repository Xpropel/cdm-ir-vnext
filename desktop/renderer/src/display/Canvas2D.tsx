import { useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import {
  chooseFocusViewport,
  clientToWorld,
  containZoom,
  displayedPixelSize,
  drawerFreeRect,
  inflateRect,
  initialRotationForPixels,
  pngToDisplayed,
  worldBoxToLocalRect,
  worldToLocal,
  worldToPng,
  type DisplayRotation,
  type PixelRect,
} from "./coords";
import {
  chipText,
  compareMarks,
  estimateChipWidth,
  findingAtWorld,
  marksInView,
  mergeMarks,
  placeChips,
} from "./findingMarks";
import { FindingOverlayToggle } from "./FindingOverlayToggle";
import { FindingPopover, type PopoverPlacement } from "./FindingPopover";
import { hitIndexAlignedWithRender } from "./hitQuery";
import { formatPickPayload } from "./pickPayload";
import { RotateButton } from "./RotateButton";
import {
  boxClickAtClient,
  clearActiveFinding,
  cycleDisplayRotation,
  ensureDecodedSheet,
  focusFindingInPlan,
  formatCanvasSelection,
  getDecodedSheetBitmap,
  initDisplayRotationFromPixels,
  MAX_ZOOM,
  MIN_ZOOM,
  pickAtClient,
  selectFindingMark,
  setActivePane,
  setFindingOverlayVisible,
  settleViewFocus,
  setViewport,
  sheetNumberFor,
  subscribeDecodedSheet,
  useApp,
} from "../state/store";

/** Settings can later expose this; pinch / cmd+ctrl+scroll only. */
export const WHEEL_ZOOM_DAMPING = 0.01;
export { MIN_ZOOM, MAX_ZOOM };
const HUD_IDLE_MS = 2400;
const PICK_DRAG_PX = 4;
/** Full-sheet zoom (~0.1–0.2) shrinks a text note to a few pixels; marks never go below this. */
const MARK_MIN_PX = 14;
const MARK_PAD_PX = 3;
const CHIP_H = 18;
const CHIP_GAP_PX = 2;
const FOCUS_MARGIN_PX = 32;
const FOCUS_MAX_ZOOM = 2.5;
/** A focus never zooms in past the point where a quarter of the sheet's width is on screen. */
const FOCUS_MIN_SHEET_FRACTION = 0.25;
const POPOVER_W = 320;
const CHROME_TOP_PX = 48;
const CHROME_BOTTOM_PX = 56;

function clampZoom(value: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, value));
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), Math.max(min, max));
}

/** Wrap-local area that no open drawer or canvas chrome covers. */
function visibleCanvasRect(wrap: HTMLElement): PixelRect {
  const openDrawer = (id: string): DOMRect | null => {
    const drawer = document.getElementById(id);
    return drawer?.dataset.open === "true" ? drawer.getBoundingClientRect() : null;
  };
  return drawerFreeRect(
    wrap.getBoundingClientRect(),
    openDrawer("cdm-drawer-left"),
    openDrawer("cdm-drawer-right"),
    { top: CHROME_TOP_PX, bottom: CHROME_BOTTOM_PX },
  );
}

function unionRect(a: PixelRect, b: PixelRect): PixelRect {
  const left = Math.min(a.left, b.left);
  const top = Math.min(a.top, b.top);
  return {
    left,
    top,
    width: Math.max(a.left + a.width, b.left + b.width) - left,
    height: Math.max(a.top + a.height, b.top + b.height) - top,
  };
}

/** Beside the anchor (right, else left), inside the visible area; top-left of it without an anchor. */
function placePopover(anchor: PixelRect | null, safe: PixelRect): PopoverPlacement {
  const width = Math.max(200, Math.min(POPOVER_W, safe.width - 16));
  const minLeft = safe.left + 8;
  const maxLeft = safe.left + safe.width - width - 8;
  const bottom = safe.top + safe.height - 8;
  if (!anchor) {
    return { left: minLeft, top: safe.top + 8, width, maxHeight: Math.max(160, bottom - safe.top - 8) };
  }
  let left = anchor.left + anchor.width + 10;
  if (left > maxLeft) left = anchor.left - width - 10;
  left = clamp(left, minLeft, maxLeft);
  const top = clamp(anchor.top, safe.top + 8, bottom - 240);
  return { left, top, width, maxHeight: Math.max(160, bottom - top) };
}

export function Canvas2D({ paneId }: { paneId: string }) {
  const app = useApp();
  const pane = app.panes.find((item) => item.id === paneId);
  const {
    tab,
    loadError,
    interactionMode,
    interactionTool,
  } = app;
  const pngSrc = pane?.pngSrc ?? app.pngSrc;
  const rendering = pane?.rendering ?? app.rendering;
  const render = pane?.render ?? app.render;
  const drawingId = pane?.drawingId ?? app.drawingId;
  const regionId = pane?.regionId ?? app.regionId;
  const renderKind = pane?.renderKind ?? app.renderKind;
  const activeObject = pane?.activeObject ?? app.activeObject;
  const findingHighlights = pane?.findingHighlights ?? app.findingHighlights;
  const selectionRegion = pane?.selectionRegion ?? app.selectionRegion;
  const boxDraft = pane?.boxDraft ?? app.boxDraft;
  const hitIndex = pane?.hitIndex ?? app.hitIndex;
  const hitHint = pane?.hitHint ?? app.hitHint;
  // Left by a jump from a 3D component: what this sheet could not highlight.
  const sourceNote =
    app.sceneSourceNote && app.sceneSourceNote.drawingId === drawingId ? app.sceneSourceNote.text : null;
  const displayRotation = pane?.displayRotation ?? app.displayRotation;
  const viewFitSeq = pane?.viewFitSeq ?? app.viewFitSeq;
  const hitIndexStatus = pane?.hitIndexStatus ?? app.hitIndexStatus;
  const viewFocus = pane?.viewFocus ?? null;
  const isActive = app.activePaneId === paneId;
  const { findingOverlayVisible, activeFinding } = app;
  const storedEntry =
    drawingId && Object.hasOwn(app.storedFindings, drawingId) ? app.storedFindings[drawingId] : undefined;
  const revealedEntry =
    drawingId && Object.hasOwn(app.revealedFindings, drawingId) ? app.revealedFindings[drawingId] : undefined;
  const marks = useMemo(
    () => mergeMarks(storedEntry?.items ?? [], revealedEntry?.items ?? []),
    [storedEntry, revealedEntry],
  );
  // Most severe first: chips stack in this order, so severe ones stay nearest their boxes.
  const drawableMarks = useMemo(
    () => marks.filter((mark) => mark.boxes.length > 0).sort(compareMarks),
    [marks],
  );
  const wrapRef = useRef<HTMLDivElement>(null);
  const wrapSizeRef = useRef({ w: 0, h: 0 });
  const skipFitFromHiddenRef = useRef(false);
  const imgRef = useRef<HTMLImageElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const zoomRef = useRef(1);
  const panRef = useRef({ x: 0, y: 0 });
  const rotationRef = useRef(displayRotation);
  rotationRef.current = displayRotation;
  const naturalRef = useRef({ w: 0, h: 0 });
  const lastPlacedKeyRef = useRef<string>("");
  const idleTimer = useRef<number | null>(null);
  const spacePan = useRef(false);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [panning, setPanning] = useState(false);
  const [hudIdle, setHudIdle] = useState(false);
  const [draftPointer, setDraftPointer] = useState<{ x: number; y: number } | null>(null);
  const [natural, setNatural] = useState({ w: 0, h: 0 });
  const [wrapSize, setWrapSize] = useState({ w: 0, h: 0 });
  const [, setBitmapTick] = useState(0);

  const renderPngUrl = render?.png_url ?? null;
  const sheetBitmap = getDecodedSheetBitmap(renderPngUrl);

  // Subscribe so cold sheets seamlessly promote to the zero-stall GPU ImageBitmap canvas once decoded
  useEffect(() => {
    if (!renderPngUrl || getDecodedSheetBitmap(renderPngUrl)) return;
    const unsub = subscribeDecodedSheet(renderPngUrl, () => setBitmapTick((v) => v + 1));
    void ensureDecodedSheet(renderPngUrl);
    return unsub;
  }, [renderPngUrl]);

  const drag = useRef<{
    x: number;
    y: number;
    panX: number;
    panY: number;
    moved: boolean;
    pan: boolean;
  } | null>(null);

  const commitZoom = (nextZoom: number): void => {
    zoomRef.current = nextZoom;
    setZoom(nextZoom);
    setViewport(nextZoom, panRef.current.x, panRef.current.y, paneId);
  };

  const commitPan = (nextPan: { x: number; y: number }): void => {
    panRef.current = nextPan;
    setPan(nextPan);
    setViewport(zoomRef.current, nextPan.x, nextPan.y, paneId);
  };

  const pokeHud = (): void => {
    setHudIdle(false);
    if (idleTimer.current !== null) window.clearTimeout(idleTimer.current);
    idleTimer.current = window.setTimeout(() => setHudIdle(true), HUD_IDLE_MS);
  };

  const fitContain = (rotation: DisplayRotation, width: number, height: number) => {
    const wrap = wrapRef.current;
    if (!wrap || !width) return;
    const [dispW, dispH] = displayedPixelSize([width, height], rotation);
    const next = clampZoom(Math.min(wrap.clientWidth / dispW, wrap.clientHeight / dispH));
    commitZoom(next);
    commitPan({
      x: (wrap.clientWidth - dispW * next) / 2,
      y: (wrap.clientHeight - dispH * next) / 2,
    });
  };

  // Synchronously place the viewport on a new sheet BEFORE the browser paints (zero zoom=1 flash / double jump)
  const applyInitialViewport = (width: number, height: number): void => {
    if (!width || !height) return;
    const rotation = initialRotationForPixels(width, height);
    naturalRef.current = { w: width, h: height };
    setNatural({ w: width, h: height });
    initDisplayRotationFromPixels(width, height, paneId);
    const wrap = wrapRef.current;
    const pendingFocus = viewFocus && viewFocus.drawingId === drawingId ? viewFocus : null;
    const vb = hitIndexAlignedWithRender(hitIndex, render, { w: width, h: height })
      ? hitIndex?.view_xyxy
      : (render?.world_xyxy ?? null);
    const px: [number, number] = [width, height];
    if (pendingFocus && wrap?.clientWidth && wrap.clientHeight && vb) {
      const chosen = chooseFocusViewport(pendingFocus.frames, vb, px, rotation, visibleCanvasRect(wrap), {
        marginPx: FOCUS_MARGIN_PX,
        maxZoom: FOCUS_MAX_ZOOM,
        minZoom: MIN_ZOOM,
        minVisibleFraction: FOCUS_MIN_SHEET_FRACTION,
        floorZoom: containZoom(px, rotation, wrap.clientWidth, wrap.clientHeight),
      });
      if (chosen) {
        commitZoom(chosen.viewport.zoom);
        commitPan({ x: chosen.viewport.pan_x, y: chosen.viewport.pan_y });
        settleViewFocus(pendingFocus.seq, paneId);
        return;
      }
    }
    fitContain(rotation, width, height);
  };

  const sheetPlaceKey = `${drawingId}|${renderPngUrl ?? ""}|${pngSrc ?? ""}`;
  useLayoutEffect(() => {
    if (!pngSrc) {
      naturalRef.current = { w: 0, h: 0 };
      lastPlacedKeyRef.current = "";
      setNatural({ w: 0, h: 0 });
      return;
    }
    const bmp = getDecodedSheetBitmap(renderPngUrl);
    if (bmp && bmp.width > 0 && bmp.height > 0) {
      lastPlacedKeyRef.current = sheetPlaceKey;
      applyInitialViewport(bmp.width, bmp.height);
      return;
    }
    const px = render?.pixel_size;
    if (px && px[0] > 0 && px[1] > 0) {
      lastPlacedKeyRef.current = sheetPlaceKey;
      applyInitialViewport(px[0], px[1]);
      return;
    }
    const img = imgRef.current;
    if (img && img.complete && img.naturalWidth > 0) {
      lastPlacedKeyRef.current = sheetPlaceKey;
      applyInitialViewport(img.naturalWidth, img.naturalHeight);
    }
  }, [sheetPlaceKey]);

  useEffect(() => {
    pokeHud();
    return () => {
      if (idleTimer.current !== null) window.clearTimeout(idleTimer.current);
    };
  }, [drawingId, regionId, renderKind, pngSrc]);

  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap || !pngSrc) return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      if (frame) cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const box = wrapRef.current;
        const nat = naturalRef.current;
        const dimW = nat.w || imgRef.current?.naturalWidth || 0;
        const dimH = nat.h || imgRef.current?.naturalHeight || 0;
        if (!box) return;
        const w = box.clientWidth;
        const h = box.clientHeight;
        setWrapSize((prevSize) => (prevSize.w === w && prevSize.h === h ? prevSize : { w, h }));
        if (!dimW || !dimH) return;
        if (w === 0 || h === 0) {
          skipFitFromHiddenRef.current = true;
          wrapSizeRef.current = { w, h };
          return;
        }
        const prev = wrapSizeRef.current;
        wrapSizeRef.current = { w, h };
        if (skipFitFromHiddenRef.current || prev.w === 0 || prev.h === 0) {
          skipFitFromHiddenRef.current = false;
          return;
        }
        fitContain(rotationRef.current, dimW, dimH);
      });
    });
    observer.observe(wrap);
    return () => {
      observer.disconnect();
      if (frame) cancelAnimationFrame(frame);
    };
  }, [pngSrc]);

  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    const onWheel = (event: WheelEvent) => {
      if (event.target instanceof Element && event.target.closest(".cdm-finding-popover")) return;
      event.preventDefault();
      if (!isActive) setActivePane(paneId);
      pokeHud();
      const wantsZoom = event.ctrlKey || event.metaKey;
      if (!wantsZoom) {
        const current = panRef.current;
        commitPan({ x: current.x - event.deltaX, y: current.y - event.deltaY });
        return;
      }
      const rect = wrap.getBoundingClientRect();
      const cx = event.clientX - rect.left;
      const cy = event.clientY - rect.top;
      const prev = zoomRef.current;
      const next = clampZoom(prev * Math.exp(-event.deltaY * WHEEL_ZOOM_DAMPING));
      if (next === prev) return;
      const scale = next / prev;
      const current = panRef.current;
      commitZoom(next);
      commitPan({ x: cx - (cx - current.x) * scale, y: cy - (cy - current.y) * scale });
    };
    wrap.addEventListener("wheel", onWheel, { passive: false });
    return () => wrap.removeEventListener("wheel", onWheel);
  }, [paneId, isActive]);

  useEffect(() => {
    if (tab !== "2d") spacePan.current = false;
    const onKey = (event: KeyboardEvent): void => {
      const target = event.target;
      if (target instanceof HTMLElement && target.closest("textarea, input, [contenteditable]")) {
        return;
      }
      if (event.code === "Space") {
        spacePan.current = tab === "2d" && event.type === "keydown";
      }
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("keyup", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("keyup", onKey);
    };
  }, [tab]);

  const viewportNow = () => ({ zoom, pan_x: pan.x, pan_y: pan.y });

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (!isActive) setActivePane(paneId);
    event.currentTarget.setPointerCapture(event.pointerId);
    const middle = event.button === 1;
    const allowPan =
      interactionMode === "shower" ||
      interactionTool === "pick" ||
      middle ||
      spacePan.current;
    drag.current = {
      x: event.clientX,
      y: event.clientY,
      panX: pan.x,
      panY: pan.y,
      moved: false,
      pan: allowPan,
    };
    if (allowPan) setPanning(true);
    pokeHud();
  };

  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    pokeHud();
    if (interactionMode === "interactor" && interactionTool === "box" && boxDraft) {
      setDraftPointer({ x: event.clientX, y: event.clientY });
    }
    if (!drag.current) return;
    const dx = event.clientX - drag.current.x;
    const dy = event.clientY - drag.current.y;
    if (!drag.current.moved && Math.hypot(dx, dy) > PICK_DRAG_PX) {
      drag.current.moved = true;
    }
    if (drag.current.pan && (interactionMode === "shower" || drag.current.moved || spacePan.current)) {
      commitPan({
        x: drag.current.panX + dx,
        y: drag.current.panY + dy,
      });
    }
  };

  const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
    const gesture = drag.current;
    drag.current = null;
    setPanning(false);
    if (gesture && !gesture.moved && interactionMode === "shower" && event.type === "pointerup") {
      selectMarkAtClient(event.clientX, event.clientY);
      return;
    }
    if (!gesture || interactionMode !== "interactor") return;
    const wrap = wrapRef.current?.getBoundingClientRect();
    if (!wrap) return;
    const view = viewportNow();
    if (interactionTool === "box") {
      boxClickAtClient(event.clientX, event.clientY, wrap, view, paneId);
      return;
    }
    if (gesture.moved) return;
    if (interactionTool === "pick") {
      pickAtClient(event.clientX, event.clientY, wrap, view, paneId);
    }
  };

  const onImageLoad = () => {
    const img = imgRef.current;
    if (!img || !img.naturalWidth) return;
    // Skip duplicate layout if useLayoutEffect already placed this exact sheet via bitmap or pixel_size
    if (
      lastPlacedKeyRef.current === sheetPlaceKey &&
      naturalRef.current.w === img.naturalWidth &&
      naturalRef.current.h === img.naturalHeight &&
      !viewFocus
    ) {
      return;
    }
    lastPlacedKeyRef.current = sheetPlaceKey;
    applyInitialViewport(img.naturalWidth, img.naturalHeight);
  };

  const prevRotation = useRef(displayRotation);
  useEffect(() => {
    if (prevRotation.current === displayRotation) return;
    const previous = prevRotation.current;
    prevRotation.current = displayRotation;
    const dimW = naturalRef.current.w || imgRef.current?.naturalWidth || 0;
    const dimH = naturalRef.current.h || imgRef.current?.naturalHeight || 0;
    if (!dimW || !dimH) return;
    const size: [number, number] = [dimW, dimH];
    const [ow, oh] = displayedPixelSize(size, previous);
    const [nw, nh] = displayedPixelSize(size, displayRotation);
    const z = zoomRef.current;
    const cx = (ow / 2) * z + panRef.current.x;
    const cy = (oh / 2) * z + panRef.current.y;
    commitPan({ x: cx - (nw / 2) * z, y: cy - (nh / 2) * z });
  }, [displayRotation]);

  useEffect(() => {
    if (!viewFitSeq) return;
    const dimW = naturalRef.current.w || imgRef.current?.naturalWidth || 0;
    const dimH = naturalRef.current.h || imgRef.current?.naturalHeight || 0;
    if (!dimW || !dimH) return;
    fitContain(displayRotation, dimW, dimH);
  }, [viewFitSeq]);

  const onRotate = () => {
    cycleDisplayRotation(paneId);
  };

  const showMask = rendering && render?.cache_hit === false;
  const caption = formatCanvasSelection(app, drawingId);
  const pickPayload = interactionMode === "interactor" ? formatPickPayload(activeObject) : "";
  const aligned = hitIndexAlignedWithRender(hitIndex, render, natural.w ? natural : null);
  const viewBox = aligned ? hitIndex?.view_xyxy : (render?.world_xyxy ?? null);
  const pixels = aligned ? hitIndex?.pixel_size : (render?.pixel_size ?? null);
  const view = viewportNow();

  const focusRequest = viewFocus && viewFocus.drawingId === drawingId ? viewFocus : null;
  useEffect(() => {
    if (!focusRequest || !natural.w || !viewBox || !pixels) return;
    // One frame later so onImageLoad's fit and the portrait auto-rotation have settled.
    const frame = requestAnimationFrame(() => {
      const wrap = wrapRef.current;
      if (!wrap?.clientWidth || !wrap.clientHeight) return;
      const rotation = rotationRef.current;
      // A frame is shown no further out than fit-to-window; past that the next,
      // tighter frame (the most severe finding) is used instead.
      const chosen = chooseFocusViewport(focusRequest.frames, viewBox, pixels, rotation, visibleCanvasRect(wrap), {
        marginPx: FOCUS_MARGIN_PX,
        maxZoom: FOCUS_MAX_ZOOM,
        minZoom: MIN_ZOOM,
        minVisibleFraction: FOCUS_MIN_SHEET_FRACTION,
        floorZoom: containZoom(pixels, rotation, wrap.clientWidth, wrap.clientHeight),
      });
      if (chosen) {
        commitZoom(chosen.viewport.zoom);
        commitPan({ x: chosen.viewport.pan_x, y: chosen.viewport.pan_y });
      }
      settleViewFocus(focusRequest.seq, paneId);
    });
    return () => cancelAnimationFrame(frame);
  }, [focusRequest?.seq, natural.w, natural.h, displayRotation, viewBox, pixels]);

  const framedMarks = useMemo(() => marksInView(drawableMarks, viewBox), [drawableMarks, viewBox]);
  const alignmentSettled = hitIndex !== null || hitIndexStatus === "unavailable";
  const marksOn = findingOverlayVisible && aligned && natural.w > 0 && Boolean(viewBox && pixels);
  const unalignedHint =
    findingOverlayVisible && framedMarks.length > 0 && alignmentSettled && !aligned ? "标注位置可能不准" : null;
  const focusFindingId = revealedEntry?.focus_finding_id ?? null;
  const markBoxes =
    marksOn && viewBox && pixels
      ? framedMarks.flatMap((mark) =>
          mark.boxes.map((box, index) => ({
            key: `${mark.finding_id}:${index}`,
            mark,
            rect: inflateRect(worldBoxToLocalRect(box, view, viewBox, pixels, displayRotation), MARK_PAD_PX, MARK_MIN_PX),
          })),
        )
      : [];
  const chipAnchors = new Map<string, PixelRect>();
  for (const { mark, rect } of markBoxes) {
    const prev = chipAnchors.get(mark.finding_id);
    if (!prev || rect.top < prev.top || (rect.top === prev.top && rect.left < prev.left)) {
      chipAnchors.set(mark.finding_id, rect);
    }
  }
  const chips = placeChips(
    framedMarks.flatMap((mark) => {
      const anchor = chipAnchors.get(mark.finding_id);
      return anchor
        ? [{ id: mark.finding_id, anchor, width: estimateChipWidth(chipText(mark)), height: CHIP_H }]
        : [];
    }),
    markBoxes.map((item) => item.rect),
    { gap: CHIP_GAP_PX, bounds: wrapRef.current && markBoxes.length ? visibleCanvasRect(wrapRef.current) : null },
  );
  const markById = new Map(framedMarks.map((mark) => [mark.finding_id, mark]));
  const activeMark =
    activeFinding && activeFinding.paneId === paneId && activeFinding.drawingId === drawingId
      ? (marks.find((mark) => mark.finding_id === activeFinding.findingId) ?? null)
      : null;
  const activeChip = activeMark ? chips.find((chip) => chip.id === activeMark.finding_id) : undefined;
  const activeAnchor = activeMark ? chipAnchors.get(activeMark.finding_id) : undefined;
  const popoverPlacement =
    activeMark && wrapRef.current
      ? placePopover(
          activeChip && activeAnchor ? unionRect(activeChip, activeAnchor) : (activeAnchor ?? null),
          visibleCanvasRect(wrapRef.current),
        )
      : null;

  const selectMarkAtClient = (clientX: number, clientY: number): void => {
    const wrap = wrapRef.current?.getBoundingClientRect();
    if (!wrap || !marksOn || !viewBox || !pixels) return;
    const world = clientToWorld(clientX, clientY, wrap, view, viewBox, pixels, displayRotation);
    const pixelsPerWorld = (pixels[0] / Math.max(Math.abs(viewBox[2] - viewBox[0]), 1e-9)) * zoom;
    const hit = world ? findingAtWorld(framedMarks, world.x, world.y, MARK_MIN_PX / 2 / pixelsPerWorld) : null;
    if (hit) selectFindingMark(hit.finding_id, paneId);
    else if (activeMark) clearActiveFinding();
  };
  const stageW = natural.w || sheetBitmap?.width || pixels?.[0] || 0;
  const stageH = natural.h || sheetBitmap?.height || pixels?.[1] || 0;
  const [dispW, dispH] = stageW ? displayedPixelSize([stageW, stageH], displayRotation) : [0, 0];

  // Blit pre-decoded ImageBitmap directly onto a single viewport-sized GPU canvas synchronously before paint
  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap || !sheetBitmap || !stageW || !stageH || tab !== "2d") return;
    const w = wrap.clientWidth;
    const h = wrap.clientHeight;
    if (!w || !h) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetW = Math.max(1, Math.round(w * dpr));
    const targetH = Math.max(1, Math.round(h * dpr));
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    const ctx = canvas.getContext("2d", { alpha: false });
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, w, h);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
    ctx.translate(pan.x, pan.y);
    ctx.scale(zoom, zoom);
    ctx.translate(dispW / 2, dispH / 2);
    if (displayRotation) {
      ctx.rotate((displayRotation * Math.PI) / 180);
    }
    ctx.drawImage(sheetBitmap, -stageW / 2, -stageH / 2, stageW, stageH);
  }, [sheetBitmap, pan.x, pan.y, zoom, displayRotation, stageW, stageH, dispW, dispH, wrapSize.w, wrapSize.h, tab]);
  const highlightSources =
    findingHighlights.length > 0
      ? findingHighlights
      : activeObject?.bbox
        ? [{ object_id: activeObject.object_id, bbox: activeObject.bbox }]
        : [];
  const highlightBoxes =
    viewBox && pixels
      ? highlightSources.flatMap((entity, index) => {
          const box = entity.bbox;
          if (!box || box.length !== 4) return [];
          const [xmin, ymin, xmax, ymax] = box;
          const corners = [
            worldToPng(xmin, ymin, viewBox, pixels),
            worldToPng(xmin, ymax, viewBox, pixels),
            worldToPng(xmax, ymin, viewBox, pixels),
            worldToPng(xmax, ymax, viewBox, pixels),
          ].map((point) => pngToDisplayed(point, pixels, displayRotation));
          const left = Math.min(...corners.map((item) => item.x));
          const top = Math.min(...corners.map((item) => item.y));
          const right = Math.max(...corners.map((item) => item.x));
          const bottom = Math.max(...corners.map((item) => item.y));
          const pad = 3;
          return [{
            key: entity.object_id || `highlight-${index}`,
            left: left - pad,
            top: top - pad,
            width: Math.max(right - left, 2) + pad * 2,
            height: Math.max(bottom - top, 2) + pad * 2,
          }];
        })
      : [];
  const draftBox =
    boxDraft && draftPointer && viewBox && pixels && wrapRef.current
      ? (() => {
          const wrap = wrapRef.current!.getBoundingClientRect();
          const first = worldToLocal(
            boxDraft.first.x,
            boxDraft.first.y,
            view,
            viewBox,
            pixels,
            displayRotation,
          );
          const second = {
            x: draftPointer.x - wrap.left,
            y: draftPointer.y - wrap.top,
          };
          return {
            left: Math.min(first.x, second.x),
            top: Math.min(first.y, second.y),
            width: Math.abs(second.x - first.x),
            height: Math.abs(second.y - first.y),
          };
        })()
      : null;
  const regionBox =
    selectionRegion && viewBox && pixels
      ? (() => {
          const corners = [
            worldToLocal(selectionRegion.xmin, selectionRegion.ymin, view, viewBox, pixels, displayRotation),
            worldToLocal(selectionRegion.xmin, selectionRegion.ymax, view, viewBox, pixels, displayRotation),
            worldToLocal(selectionRegion.xmax, selectionRegion.ymin, view, viewBox, pixels, displayRotation),
            worldToLocal(selectionRegion.xmax, selectionRegion.ymax, view, viewBox, pixels, displayRotation),
          ];
          const left = Math.min(...corners.map((item) => item.x));
          const top = Math.min(...corners.map((item) => item.y));
          const right = Math.max(...corners.map((item) => item.x));
          const bottom = Math.max(...corners.map((item) => item.y));
          return {
            left,
            top,
            width: Math.abs(right - left),
            height: Math.abs(bottom - top),
          };
        })()
      : null;

  return (
    <div
      ref={wrapRef}
      className="cdm-canvas-wrap"
      data-interaction={interactionMode}
      data-tool={interactionTool}
      data-panning={panning}
      data-rotation={displayRotation}
      data-pane-id={paneId}
      data-pane-active={isActive}
      data-has-rotate={pngSrc ? "true" : "false"}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
    >
      {pngSrc ? (
        <>
          {sheetBitmap ? (
            <canvas
              ref={canvasRef}
              className="cdm-canvas-stage-canvas"
              aria-label={`${render?.drawing_id ?? "sheet"} preview`}
            />
          ) : null}
          <div
            className="cdm-canvas-stage-layer"
            style={{
              width: dispW || undefined,
              height: dispH || undefined,
              transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
            }}
          >
            {!sheetBitmap ? (
              <img
                ref={imgRef}
                className="cdm-canvas-stage"
                src={pngSrc}
                decoding="async"
                alt={`${render?.drawing_id ?? "sheet"} preview`}
                onLoad={onImageLoad}
                style={
                  stageW
                    ? {
                        width: stageW,
                        height: stageH,
                        left: (dispW - stageW) / 2,
                        top: (dispH - stageH) / 2,
                        transform: `rotate(${displayRotation}deg)`,
                      }
                    : undefined
                }
              />
            ) : null}
            {highlightBoxes.map((box) => (
              <div
                key={box.key}
                className="cdm-hit-overlay"
                data-finding="true"
                style={{ left: box.left, top: box.top, width: box.width, height: box.height }}
              />
            ))}
          </div>
        </>
      ) : (
        <div className="cdm-canvas-empty cdm-overlay">
          {pane?.loadError || (isActive ? loadError : null) || "尚未选图"}
        </div>
      )}
      {regionBox ? (
        <div className="cdm-hit-overlay" data-region="true" style={regionBox} />
      ) : null}
      {draftBox ? (
        <div className="cdm-box-draft" style={draftBox} />
      ) : null}
      {markBoxes.length ? (
        <div className="cdm-finding-layer">
          {[...markBoxes].reverse().map(({ key, mark, rect }) => (
            <div
              key={key}
              className="cdm-finding-mark"
              data-severity={mark.severity}
              data-revealed={mark.revealed}
              data-active={activeMark?.finding_id === mark.finding_id}
              style={rect}
            />
          ))}
          {chips.map((chip) => {
            const mark = markById.get(chip.id);
            if (!mark) return null;
            const active = activeMark?.finding_id === mark.finding_id;
            return (
              <button
                key={chip.id}
                type="button"
                className="cdm-finding-chip"
                data-severity={mark.severity}
                data-active={active}
                data-focus={focusFindingId === mark.finding_id}
                style={{ left: chip.left, top: chip.top }}
                title={mark.title}
                onPointerDown={(event) => event.stopPropagation()}
                onClick={() => (active ? clearActiveFinding() : selectFindingMark(mark.finding_id, paneId))}
              >
                {chipText(mark)}
              </button>
            );
          })}
        </div>
      ) : null}
      {showMask ? <div className="cdm-overlay">渲染中</div> : null}
      {pngSrc ? <RotateButton rotation={displayRotation} onCycle={onRotate} /> : null}
      {pngSrc && framedMarks.length ? (
        <FindingOverlayToggle
          visible={findingOverlayVisible}
          count={framedMarks.length}
          hint={unalignedHint}
          onToggle={() => setFindingOverlayVisible(!findingOverlayVisible)}
        />
      ) : null}
      {activeMark && popoverPlacement ? (
        <FindingPopover
          mark={activeMark}
          placement={popoverPlacement}
          numberFor={(id) => sheetNumberFor(id, app)}
          onClose={() => clearActiveFinding()}
          onLocatePlan={() => void focusFindingInPlan(activeMark)}
        />
      ) : null}
      {caption || pickPayload || sourceNote ? (
        <div
          className="cdm-sheet-hud cdm-glass"
          data-idle={hudIdle}
          data-has-pick={pickPayload ? "true" : undefined}
          aria-hidden="true"
        >
          {caption}
          {pickPayload ? (
            <span className="cdm-pick-payload" data-empty={activeObject ? undefined : "true"}>
              {pickPayload}
            </span>
          ) : null}
          {hitHint && interactionMode === "interactor" ? <span className="cdm-hit-hint">{hitHint}</span> : null}
          {sourceNote ? <span className="cdm-hit-hint">{sourceNote}</span> : null}
        </div>
      ) : null}
    </div>
  );
}
