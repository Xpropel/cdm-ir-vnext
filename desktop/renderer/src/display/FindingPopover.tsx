import {
  basisMemberText,
  categoryLabel,
  componentText,
  severityLabel,
  sheetHeading,
  type FindingMark,
} from "./findingMarks";

export type PopoverPlacement = { left: number; top: number; width: number; maxHeight: number };

const HANDLES_SHOWN = 12;
const COMPONENTS_SHOWN = 6;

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
  const evidence = mark.evidence.filter(
    (item) => item.handles.length || item.note || item.boxes.length || item.components.length,
  );
  const canLocate = Boolean(mark.plan_quote || mark.plan_section || mark.plan_title || mark.title);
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
          <h4>图纸证据</h4>
          <ul className="cdm-finding-evidence">
            {evidence.map((item, index) => {
              const labels = item.components.map(componentText);
              const total = item.components.reduce((sum, component) => sum + component.count, 0);
              return (
                <li key={`${item.drawing_id}:${index}`}>
                  <span>
                    {sheetHeading(
                      item.drawing_id,
                      item.drawing_number ?? numberFor?.(item.drawing_id),
                      item.drawing_title,
                    )}
                  </span>
                  {labels.length ? (
                    <span>
                      {labels.slice(0, COMPONENTS_SHOWN).join("、")}
                      {labels.length > COMPONENTS_SHOWN ? ` 等 ${total} 个构件` : ""}
                    </span>
                  ) : item.handles.length ? (
                    <code>
                      {item.handles.slice(0, HANDLES_SHOWN).join(", ")}
                      {item.handles.length > HANDLES_SHOWN ? ` 等 ${item.handles.length} 个` : ""}
                    </code>
                  ) : item.boxes.length ? (
                    <small>图上标出 {item.boxes.length} 处</small>
                  ) : null}
                  {item.note ? <small>{item.note}</small> : null}
                </li>
              );
            })}
          </ul>
        </section>
      ) : null}
      {mark.assist_basis.length ? (
        <section>
          <h4>模型识别</h4>
          <ul className="cdm-finding-basis">
            {mark.assist_basis.map((entry, index) => (
              <li key={`${entry.drawing_id ?? ""}:${index}`}>
                <span className="cdm-finding-basis-tag" data-verified={entry.verified}>
                  {entry.label}
                </span>
                <span>{basisMemberText(entry)}</span>
                {entry.drawing_id && entry.drawing_id !== mark.drawing_id ? (
                  <small>{numberFor?.(entry.drawing_id) ?? entry.drawing_id}</small>
                ) : null}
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
