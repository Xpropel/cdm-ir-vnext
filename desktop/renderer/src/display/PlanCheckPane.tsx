import { runPlanCrossCheck, useApp } from "../state/store";
import { PlanFindingList } from "./PlanFindingList";

const EMPTY_COPY = {
  idle: "提出核对 / 校核 / 比对要求后，问题将按列表列在这里。以图纸为准；方案与图纸不符记为方案的问题。",
  no_doc: "先在上半选择一份已入库方案。",
  no_issues: "引擎未列出偏差或缺失。这是建议，不是签发。",
  insufficient: "图纸侧还没有可对的 typed 参数，不能判定符合。",
} as const;

export function PlanCheckPane() {
  const {
    planActiveEntryId,
    planCheckOpen,
    planCheckFilename,
    planCheckFindings,
    planCheckCounts,
    planCheckEmptyReason,
    planLoading,
  } = useApp();
  const counts = planCheckCounts || {};
  const showList = planCheckFindings.length > 0;
  const showEmpty = !showList || (planCheckEmptyReason === "insufficient" && planCheckOpen);

  return (
    <>
      <header className="cdm-panel-head">
        <span>核对区 · 以图纸为准 · 待确认</span>
        <button
          type="button"
          className="cdm-plan-check-btn"
          disabled={!planActiveEntryId || planLoading}
          onClick={() => void runPlanCrossCheck(planActiveEntryId || undefined)}
        >
          对照图纸核对
        </button>
      </header>
      {planCheckFilename ? <p className="cdm-plan-summary">{planCheckFilename}</p> : null}
      <div className="cdm-plan-count-row" aria-label="核对计数">
        <span className="cdm-plan-badge" data-severity="P0">
          P0 {counts.p0 ?? 0}
        </span>
        <span className="cdm-plan-badge" data-severity="P1">
          P1 {counts.p1 ?? 0}
        </span>
        <span className="cdm-plan-badge" data-severity="P2">
          P2 {counts.p2 ?? 0}
        </span>
        <span className="cdm-plan-badge" data-severity="insufficient">
          资料不足 {counts.insufficient ?? 0}
        </span>
        <span className="cdm-plan-badge" data-status="consistent">
          一致 {counts.consistent ?? 0}
        </span>
        <span className="cdm-plan-badge" data-status="deviation">
          偏差 {counts.deviation ?? 0}
        </span>
        <span className="cdm-plan-badge" data-status="missing_in_drawing">
          图缺 {counts.missing_in_drawing ?? 0}
        </span>
        <span className="cdm-plan-badge" data-status="missing_in_plan">
          方案缺 {counts.missing_in_plan ?? 0}
        </span>
      </div>
      {showEmpty && !showList ? (
        <div className="cdm-history-empty">{EMPTY_COPY[planCheckEmptyReason]}</div>
      ) : null}
      {showEmpty && showList ? (
        <p className="cdm-plan-summary">{EMPTY_COPY.insufficient}</p>
      ) : null}
      {showList ? <PlanFindingList findings={planCheckFindings} /> : null}
    </>
  );
}
