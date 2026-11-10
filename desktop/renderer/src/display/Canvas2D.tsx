import { useEffect, useRef, useState, type PointerEvent } from "react";
import {
  displayedPixelSize,
  initialRotationForPixels,
  pngToDisplayed,
  worldToLocal,
  worldToPng,
  type DisplayRotation,
} from "./coords";
import { hitIndexAlignedWithRender } from "./hitQuery";
import { formatPickPayload } from "./pickPayload";
import { RotateButton } from "./RotateButton";
import {
  boxClickAtClient,
  cycleDisplayRotation,
  formatCanvasSelection,
  initDisplayRotationFromPixels,
  MAX_ZOOM,
  MIN_ZOOM,
  pickAtClient,
  setActivePane,
  setViewport,
  useApp,
} from "../state/store";

/** Settings can later expose this; pinch / cmd+ctrl+scroll only. */
export const WHEEL_ZOOM_DAMPING = 0.01;
export { MIN_ZOOM, MAX_ZOOM };
const HUD_IDLE_MS = 2400;
const PICK_DRAG_PX = 4;

function clampZoom(value: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, value));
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
  const displayRotation = pane?.displayRotation ?? app.displayRotation;
  const viewFitSeq = pane?.viewFitSeq ?? app.viewFitSeq;
  const isActive = app.activePaneId === paneId;
  const wrapRef = useRef<HTMLDivElement>(null);
  const wrapSizeRef = useRef({ w: 0, h: 0 });
  const skipFitFromHiddenRef = useRef(false);
  const imgRef = useRef<HTMLImageElement>(null);
  const zoomRef = useRef(1);
  const panRef = useRef({ x: 0, y: 0 });
  const rotationRef = useRef(displayRotation);
  rotationRef.current = displayRotation;
  const idleTimer = useRef<number | null>(null);
  const spacePan = useRef(false);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [panning, setPanning] = useState(false);
  const [hudIdle, setHudIdle] = useState(false);
  const [draftPointer, setDraftPointer] = useState<{ x: number; y: number } | null>(null);
  const [natural, setNatural] = useState({ w: 0, h: 0 });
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

  useEffect(() => {
    commitZoom(1);
    commitPan({ x: 0, y: 0 });
    setNatural({ w: 0, h: 0 });
  }, [pngSrc]);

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
        const img = imgRef.current;
        if (!box || !img?.naturalWidth) return;
        const w = box.clientWidth;
        const h = box.clientHeight;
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
        fitContain(rotationRef.current, img.naturalWidth, img.naturalHeight);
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
    const width = img.naturalWidth;
    const height = img.naturalHeight;
    const rotation = initialRotationForPixels(width, height);
    setNatural({ w: width, h: height });
    initDisplayRotationFromPixels(width, height, paneId);
    fitContain(rotation, width, height);
  };

  const prevRotation = useRef(displayRotation);
  useEffect(() => {
    if (prevRotation.current === displayRotation) return;
    const previous = prevRotation.current;
    prevRotation.current = displayRotation;
    const img = imgRef.current;
    if (!img?.naturalWidth) return;
    const size: [number, number] = [img.naturalWidth, img.naturalHeight];
    const [ow, oh] = displayedPixelSize(size, previous);
    const [nw, nh] = displayedPixelSize(size, displayRotation);
    const z = zoomRef.current;
    const cx = (ow / 2) * z + panRef.current.x;
    const cy = (oh / 2) * z + panRef.current.y;
    commitPan({ x: cx - (nw / 2) * z, y: cy - (nh / 2) * z });
  }, [displayRotation]);

  useEffect(() => {
    if (!viewFitSeq) return;
    const img = imgRef.current;
    if (!img?.naturalWidth) return;
    fitContain(displayRotation, img.naturalWidth, img.naturalHeight);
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
  const stageW = natural.w || pixels?.[0] || 0;
  const stageH = natural.h || pixels?.[1] || 0;
  const [dispW, dispH] = stageW ? displayedPixelSize([stageW, stageH], displayRotation) : [0, 0];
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
        <div
          className="cdm-canvas-stage-layer"
          style={{
            width: dispW || undefined,
            height: dispH || undefined,
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          }}
        >
          <img
            ref={imgRef}
            className="cdm-canvas-stage"
            src={pngSrc}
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
          {highlightBoxes.map((box) => (
            <div
              key={box.key}
              className="cdm-hit-overlay"
              data-finding="true"
              style={{ left: box.left, top: box.top, width: box.width, height: box.height }}
            />
          ))}
        </div>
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
      {showMask ? <div className="cdm-overlay">渲染中</div> : null}
      {pngSrc ? <RotateButton rotation={displayRotation} onCycle={onRotate} /> : null}
      {caption || pickPayload ? (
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
        </div>
      ) : null}
    </div>
  );
}
