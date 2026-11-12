import { useEffect } from "react";
import { basisSummary, categoryLabel, severityLabel, sheetHeading, type FindingMark } from "./findingMarks";
import {
  focusFindingInPlan,
  loadFindingIndex,
  refreshFindings,
  revealStoredFinding,
  sheetNumberFor,
  useApp,
} from "../state/store";

function FindingRow({ mark, active, onOpen }: { mark: FindingMark; active: boolean; onOpen: () => void }) {
  const basis = basisSummary(mark.assist_basis);
  return (
    <button
      type="button"
      className="cdm-tree-row cdm-finding-row"
      data-active={active}
      title={mark.title}
      onClick={onOpen}
    >
      <span className="cdm-finding-badge" data-severity={mark.severity}>
        {severityLabel(mark.severity)}
      </span>
      <span>
        {mark.title || mark.label}
        <small>
          {categoryLabel(mark.category)}
          {mark.boxes.length ? "" : " · 图上无框"}
          {basis ? ` · ${basis}` : ""}
        </small>
      </span>
    </button>
  );
}

export function FindingListPanel() {
  const app = useApp();
  const { projectId, sheets, findingIndex, activeFinding } = app;
  const { status, groups, unplaced, total, error } = findingIndex;

  useEffect(() => {
    if (projectId && status === "idle") void loadFindingIndex();
  }, [projectId, status]);

  const sheetTitle = (drawingId: string, fallback: string | null): string =>
    fallback || sheets.find((sheet) => sheet.drawing_id === drawingId)?.title || "";
  const empty = !groups.length && !unplaced.length;

  return (
    <section className="cdm-finding-list" aria-label="问题">
      <header className="cdm-panel-head">
        <span>{total ? `未处理问题 · ${total}` : "未处理问题"}</span>
        <button
          type="button"
          className="cdm-plan-check-btn"
          disabled={!projectId || status === "loading"}
          onClick={() => void refreshFindings()}
        >
          {status === "loading" ? "刷新中…" : "刷新"}
        </button>
      </header>
      {status === "unavailable" ? <div className="cdm-history-empty">问题列表暂不可用</div> : null}
      {status === "error" && error ? <div className="cdm-error">{error}</div> : null}
      {status === "loading" && empty ? <div className="cdm-history-empty">正在加载…</div> : null}
      {status === "ready" && empty ? <div className="cdm-history-empty">暂无未处理问题</div> : null}
      {groups.map((group) => {
        const number = group.drawing_number ?? sheetNumberFor(group.drawing_id, app);
        const title = sheetTitle(group.drawing_id, group.drawing_title);
        return (
          <div key={group.drawing_id} className="cdm-finding-group">
            <div
              className="cdm-finding-group-head"
              title={number ? `${sheetHeading(group.drawing_id, number, title)} · ${group.drawing_id}` : undefined}
            >
              <span>{number ?? group.drawing_id}</span>
              <small>{title}</small>
              <em>{group.marks.length}</em>
            </div>
            {group.marks.map((mark) => (
              <FindingRow
                key={mark.finding_id}
                mark={mark}
                active={activeFinding?.findingId === mark.finding_id && activeFinding.drawingId === group.drawing_id}
                onOpen={() => void revealStoredFinding(mark.finding_id, group.drawing_id)}
              />
            ))}
          </div>
        );
      })}
      {unplaced.length ? (
        <div className="cdm-finding-group">
          <div className="cdm-finding-group-head">
            <span>未关联图纸</span>
            <small>点击在方案中定位</small>
            <em>{unplaced.length}</em>
          </div>
          {unplaced.map((mark) => (
            <FindingRow key={mark.finding_id} mark={mark} active={false} onOpen={() => void focusFindingInPlan(mark)} />
          ))}
        </div>
      ) : null}
    </section>
  );
}
