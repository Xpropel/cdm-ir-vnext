import { useCallback, useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";

export function clampSplitRatio(
  ratio: number,
  availableHeight: number,
  minTop: number,
  minBottom: number,
): number {
  if (!Number.isFinite(ratio)) return 0.4;
  if (!Number.isFinite(availableHeight) || availableHeight <= 0) {
    return Math.min(0.85, Math.max(0.15, ratio));
  }
  const safeMinTop = Math.max(0, minTop);
  const safeMinBottom = Math.max(0, minBottom);
  if (safeMinTop + safeMinBottom >= availableHeight) {
    return safeMinTop / Math.max(1, safeMinTop + safeMinBottom);
  }
  const minRatio = safeMinTop / availableHeight;
  const maxRatio = (availableHeight - safeMinBottom) / availableHeight;
  return Math.min(maxRatio, Math.max(minRatio, ratio));
}

function readStoredRatio(storageKey: string | undefined, fallback: number): number {
  if (!storageKey || typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (!raw) return fallback;
    const parsed = Number(raw);
    return Number.isFinite(parsed) && parsed > 0.05 && parsed < 0.95 ? parsed : fallback;
  } catch {
    return fallback;
  }
}

function writeStoredRatio(storageKey: string | undefined, value: number): void {
  if (!storageKey || typeof window === "undefined") return;
  try {
    window.localStorage.setItem(storageKey, value.toFixed(4));
  } catch {
    /* ignore storage errors */
  }
}

export interface VerticalSplitOptions {
  initialRatio?: number;
  minTop?: number;
  minBottom?: number;
  storageKey?: string;
}

export function useVerticalSplit(options: VerticalSplitOptions = {}) {
  const initialRatio = options.initialRatio ?? 0.4;
  const minTop = options.minTop ?? 72;
  const minBottom = options.minBottom ?? 96;
  const storageKey = options.storageKey;

  const containerRef = useRef<HTMLDivElement | null>(null);
  const separatorRef = useRef<HTMLDivElement | null>(null);
  const [topRatio, setTopRatio] = useState<number>(() => readStoredRatio(storageKey, initialRatio));
  const [dragging, setDragging] = useState(false);

  const dragRef = useRef<{
    pointerId: number;
    startY: number;
    startTopPx: number;
    available: number;
  } | null>(null);

  const applyRatio = useCallback(
    (next: number, availableHeight: number) => {
      const clamped = clampSplitRatio(next, availableHeight, minTop, minBottom);
      setTopRatio(clamped);
      writeStoredRatio(storageKey, clamped);
    },
    [minBottom, minTop, storageKey],
  );

  const finishDrag = useCallback(() => {
    if (!dragRef.current) return;
    dragRef.current = null;
    setDragging(false);
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
  }, []);

  useEffect(() => {
    if (!dragging) return;
    const onMove = (event: globalThis.PointerEvent) => {
      const active = dragRef.current;
      if (!active || event.pointerId !== active.pointerId) return;
      const nextTopPx = active.startTopPx + (event.clientY - active.startY);
      applyRatio(nextTopPx / active.available, active.available);
    };
    const onUp = (event: globalThis.PointerEvent) => {
      const active = dragRef.current;
      if (!active || event.pointerId !== active.pointerId) return;
      finishDrag();
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      finishDrag();
    };
  }, [applyRatio, dragging, finishDrag]);

  const onSeparatorPointerDown = useCallback(
    (event: PointerEvent<HTMLDivElement>) => {
      if (event.button !== 0) return;
      const container = containerRef.current;
      const separator = separatorRef.current;
      if (!container || !separator) return;
      const containerRect = container.getBoundingClientRect();
      const sepRect = separator.getBoundingClientRect();
      const available = containerRect.height - sepRect.height;
      if (available <= 0) return;
      event.preventDefault();
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {
        /* fallback to window listeners */
      }
      dragRef.current = {
        pointerId: event.pointerId,
        startY: event.clientY,
        startTopPx: Math.max(0, sepRect.top - containerRect.top),
        available,
      };
      document.body.style.cursor = "row-resize";
      document.body.style.userSelect = "none";
      setDragging(true);
    },
    [],
  );

  const onSeparatorDoubleClick = useCallback(() => {
    const container = containerRef.current;
    const separator = separatorRef.current;
    const available =
      container && separator
        ? container.getBoundingClientRect().height - separator.getBoundingClientRect().height
        : 0;
    applyRatio(initialRatio, available);
  }, [applyRatio, initialRatio]);

  const onSeparatorKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
      event.preventDefault();
      const container = containerRef.current;
      const separator = separatorRef.current;
      const available =
        container && separator
          ? container.getBoundingClientRect().height - separator.getBoundingClientRect().height
          : 0;
      const delta = event.key === "ArrowUp" ? -0.05 : 0.05;
      applyRatio(topRatio + delta, available);
    },
    [applyRatio, topRatio],
  );

  const topStyle: CSSProperties = {
    flex: `${topRatio} 1 0`,
    minHeight: minTop,
    overflow: "auto",
  };

  const bottomStyle: CSSProperties = {
    flex: `${1 - topRatio} 1 0`,
    minHeight: minBottom,
    overflow: "auto",
  };

  // Preserve the exact 4px top / 1px line / 8px bottom visual spacing while
  // providing the full 13px band as a comfortable vertical drag hit target.
  const separatorProps = {
    ref: separatorRef,
    role: "separator" as const,
    tabIndex: 0,
    "aria-orientation": "horizontal" as const,
    "aria-valuenow": Math.round(topRatio * 100),
    "aria-valuemin": 10,
    "aria-valuemax": 90,
    "data-dragging": dragging ? "true" : undefined,
    title: "上下拖动调整高度（双击重置）",
    onPointerDown: onSeparatorPointerDown,
    onDoubleClick: onSeparatorDoubleClick,
    onKeyDown: onSeparatorKeyDown,
    style: {
      flex: "0 0 auto",
      padding: "4px 0 8px",
      cursor: "row-resize",
      touchAction: "none",
      userSelect: "none",
    } as CSSProperties,
  };

  const separatorLineStyle: CSSProperties = {
    height: 1,
    background: "var(--cdm-border)",
    pointerEvents: "none",
  };

  return {
    containerRef,
    topStyle,
    bottomStyle,
    separatorProps,
    separatorLineStyle,
  };
}
