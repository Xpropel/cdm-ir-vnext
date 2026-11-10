import { useEffect, useRef, useState } from "react";
import { useApp } from "../state/store";
import { HistoryPanel } from "./HistoryPanel";

function HistoryIcon() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <path
        d="M8 3.2v4.3l2.6 1.6"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="8" cy="8" r="5.2" fill="none" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
}

function historyOpenFromQuery(): boolean {
  return new URLSearchParams(window.location.search).get("history") === "open";
}

export function HistoryFab() {
  const { sessionId } = useApp();
  const [open, setOpen] = useState(historyOpenFromQuery);
  const sessionRef = useRef(sessionId);

  useEffect(() => {
    if (sessionRef.current === sessionId) return;
    sessionRef.current = sessionId;
    setOpen(false);
  }, [sessionId]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopImmediatePropagation();
      setOpen(false);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open]);

  const close = (): void => setOpen(false);

  return (
    <>
      <button
        type="button"
        className="dsh-history-fab cdm-glass"
        data-open={open}
        aria-label={open ? "关闭历史会话" : "历史会话"}
        aria-expanded={open}
        aria-controls="dsh-history-layer"
        onClick={() => setOpen((current) => !current)}
      >
        <HistoryIcon />
      </button>
      {open ? (
        <button type="button" className="dsh-history-backdrop" aria-label="关闭历史会话" onClick={close} />
      ) : null}
      <div
        id="dsh-history-layer"
        className="dsh-history-layer cdm-glass"
        data-open={open}
        role="dialog"
        aria-label="历史会话"
        aria-hidden={!open}
      >
        {open ? <HistoryPanel onClose={close} onNavigated={close} /> : null}
      </div>
    </>
  );
}
