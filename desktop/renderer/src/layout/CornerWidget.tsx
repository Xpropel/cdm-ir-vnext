import { useEffect, useRef, useState, type ReactNode } from "react";
import { getState } from "../state/store";

export type CornerSide = "left" | "right";

export type CornerItem = {
  id: string;
  label: string;
  icon: ReactNode;
};

type CornerHandle = {
  hasPanel: () => boolean;
  closePanel: () => void;
  collapse: () => void;
};

const registry = new Set<CornerHandle>();
let escapeBound = 0;

function ChevronIcon({ dir }: { dir: "left" | "right" }) {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      {dir === "left" ? <path d="M10.2 3.5 5.8 8l4.4 4.5" /> : <path d="M5.8 3.5 10.2 8 5.8 12.5" />}
    </svg>
  );
}

function onEscape(event: KeyboardEvent): void {
  if (event.key !== "Escape") return;
  const snap = getState();
  if (snap.settingsOpen) return;
  if (snap.leftDrawerOpen || snap.rightDrawerOpen) return;
  const handles = [...registry];
  if (handles.some((item) => item.hasPanel())) {
    for (const item of handles) item.closePanel();
    return;
  }
  for (const item of handles) item.collapse();
}

type Props = {
  side: CornerSide;
  items: CornerItem[];
  panelWidth?: number | string;
  children: (id: string, close: () => void) => ReactNode;
};

export function CornerWidget({ side, items, panelWidth, children }: Props) {
  const [mode, setMode] = useState<"collapsed" | "expanded" | "panel">("expanded");
  const [active, setActive] = useState<string | null>(null);
  const barRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);

  const closePanel = (): void => {
    setActive(null);
    setMode((current) => (current === "collapsed" ? "collapsed" : "expanded"));
  };

  const collapse = (): void => {
    setActive(null);
    setMode("collapsed");
  };

  useEffect(() => {
    const handle: CornerHandle = {
      hasPanel: () => active !== null,
      closePanel,
      collapse,
    };
    registry.add(handle);
    if (escapeBound === 0) window.addEventListener("keydown", onEscape);
    escapeBound += 1;
    return () => {
      registry.delete(handle);
      escapeBound -= 1;
      if (escapeBound === 0) window.removeEventListener("keydown", onEscape);
    };
  }, [active]);

  useEffect(() => {
    if (active === null) return;
    const onDown = (event: Event): void => {
      const target = event.target as Node | null;
      if (!target) return;
      if (barRef.current?.contains(target) || panelRef.current?.contains(target)) return;
      closePanel();
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [active]);

  const expanded = mode !== "collapsed";
  const chevronDir: "left" | "right" =
    side === "left" ? (expanded ? "left" : "right") : expanded ? "right" : "left";

  const width = panelWidth ?? "min(320px, calc(100% - 24px))";

  return (
    <>
      <div
        ref={barRef}
        className={`cdm-corner cdm-glass cdm-corner-${side}`}
        data-mode={mode}
        data-side={side}
      >
        <button
          type="button"
          className="cdm-corner-btn"
          aria-label={expanded ? "折叠工具条" : "展开工具条"}
          onClick={() => {
            if (expanded) collapse();
            else setMode("expanded");
          }}
        >
          <ChevronIcon dir={chevronDir} />
        </button>
        <div className="cdm-corner-cluster">
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              className="cdm-corner-btn"
              data-active={active === item.id}
              aria-label={item.label}
              onClick={() => {
                if (active === item.id) {
                  closePanel();
                  return;
                }
                setActive(item.id);
                setMode("panel");
              }}
            >
              {item.icon}
            </button>
          ))}
        </div>
      </div>
      {active ? (
        <div
          ref={panelRef}
          className={`cdm-corner-panel cdm-glass cdm-corner-panel-${side}`}
          data-side={side}
          data-panel={active}
          style={{ width: typeof width === "number" ? `${width}px` : width }}
        >
          {children(active, closePanel)}
        </div>
      ) : null}
    </>
  );
}
