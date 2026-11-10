import { categoryLabel, severityLabel, sheetHeading, type FindingMark } from "./findingMarks";

export type PopoverPlacement = { left: number; top: number; width: number; maxHeight: number };

const HANDLES_SHOWN = 12;

export function FindingPopover({
  mark,
  placement,
  numberFor,
  onClose,
  onLocatePlan,
}: {
  mark: FindingMark;
  placement: PopoverPlacement;
  numberFor?: (drawingId: string) => string | null;
  onClose: () => void;
  onLocatePlan: () => void;
}) {
  const planSource = [mark.plan_title, mark.plan_section].filter(Boolean).join(" · ");
  const evidence = mark.evidence.filter((item) => item.handles.length || item.note);
  const canLocate = Boolean(mark.plan_quote || mark.plan_section);
  return (
    <div
      className="cdm-finding-popover"
      role="dialog"
      aria-label={mark.title || mark.label}
      data-severity={mark.severity}
      style={placement}
      onPointerDown={(event) => event.stopPropagation()}
    >
      <header className="cdm-finding-popover-head">
        <span className="cdm-finding-badge" data-severity={mark.severity}>
          {severityLabel(mark.severity)}
        </span>
        <strong>{mark.title || mark.label}</strong>
        <button type="button" className="cdm-finding-popover-close" aria-label="关闭" onClick={onClose}>
          ×
        </button>
      </header>
      <p className="cdm-finding-popover-meta">{categoryLabel(mark.category)}</p>
      {mark.reason ? (
        <section>
          <h4>理由</h4>
          <p>{mark.reason}</p>
        </section>
      ) : null}
      {mark.plan_quote ? (
        <section>
          <h4>方案原文</h4>
          <blockquote className="cdm-finding-quote">{mark.plan_quote}</blockquote>
          {planSource ? <p className="cdm-finding-popover-meta">{planSource}</p> : null}
        </section>
      ) : planSource ? (
        <section>
          <h4>方案章节</h4>
          <p>{planSource}</p>
        </section>
      ) : null}
      {mark.suggestion ? (
        <section>
          <h4>建议</h4>
          <p>{mark.suggestion}</p>
        </section>
      ) : null}
      {evidence.length ? (
        <section>
          <h4>证据图元</h4>
          <ul className="cdm-finding-evidence">
            {evidence.map((item, index) => (
              <li key={`${item.drawing_id}:${index}`}>
                <span>
                  {sheetHeading(
                    item.drawing_id,
                    item.drawing_number ?? numberFor?.(item.drawing_id),
                    item.drawing_title,
                  )}
                </span>
                {item.handles.length ? (
                  <code>
                    {item.handles.slice(0, HANDLES_SHOWN).join(", ")}
                    {item.handles.length > HANDLES_SHOWN ? ` 等 ${item.handles.length} 个` : ""}
                  </code>
                ) : null}
                {item.note ? <small>{item.note}</small> : null}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <footer className="cdm-finding-popover-foot">
        <button type="button" className="cdm-finding-locate" disabled={!canLocate} onClick={onLocatePlan}>
          在方案中定位
        </button>
      </footer>
    </div>
  );
}
