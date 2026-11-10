import type {
  PlanAlignKey,
  PlanFindingCard,
  PlanFindingSeverity,
  PlanFindingStatus,
  PlanValueCard,
} from "../api/bridge";
import { activatePlanFinding, focusPlanQuote, showFindingOnSheet, useApp } from "../state/store";

const STATUS_LABEL: Record<PlanFindingStatus, string> = {
  consistent: "一致",
  deviation: "偏差",
  missing_in_drawing: "图缺",
  missing_in_plan: "方案缺",
};

const SEVERITY_LABEL: Record<PlanFindingSeverity, string> = {
  P0: "P0",
  P1: "P1",
  P2: "P2",
  insufficient: "资料不足",
};

const PARAM_LABEL: Record<string, string> = {
  member_mark: "编号",
  concrete_grade: "强度",
  section_mm: "截面",
  slab_thickness: "板厚",
  stirrup: "箍筋",
  bar_grade: "钢筋",
  top_elevation: "梁顶标高",
  span: "跨度",
  axis_ref: "轴线",
  storey_height: "层高",
  formwork_height: "支模高度",
  prop_spacing: "立杆间距",
  design_load: "设计荷载",
};

function formatValue(value: PlanValueCard | null | undefined): string {
  if (!value) return "—";
  const norm = value.norm;
  let text = "";
  if (Array.isArray(norm)) text = norm.join("×");
  else if (norm && typeof norm === "object") text = Object.values(norm).filter((item) => item != null).join("/");
  else if (norm != null && norm !== "") text = String(norm);
  else if (value.raw != null) text = String(value.raw);
  else text = "—";
  return value.unit ? `${text} ${value.unit}` : text;
}

function statusOf(status: string): PlanFindingStatus {
  if (status === "consistent" || status === "deviation" || status === "missing_in_drawing" || status === "missing_in_plan") {
    return status;
  }
  return "missing_in_drawing";
}

function severityOf(finding: PlanFindingCard): PlanFindingSeverity {
  const raw = finding.severity;
  if (raw === "P0" || raw === "P1" || raw === "P2" || raw === "insufficient") return raw;
  if (finding.verdict === "insufficient" || finding.verdict === "unaligned_summary") return "insufficient";
  return "P2";
}

function paramLabel(paramType: string | null | undefined): string {
  if (!paramType) return "参数";
  return PARAM_LABEL[paramType] || paramType;
}

function formatAxis(axis: PlanAlignKey["axis_ref"]): string | null {
  if (axis == null || axis === "") return null;
  if (Array.isArray(axis)) {
    const text = axis.filter((item) => item != null && item !== "").join("/");
    return text || null;
  }
  return String(axis);
}

function formatAlign(finding: PlanFindingCard): string {
  const align = finding.align;
  const storey = align?.storey_id || "未对齐";
  const axis = formatAxis(align?.axis_ref) || "未对齐";
  const member = align?.member_id_norm || finding.member_id_norm || "未对齐";
  const param = paramLabel(align?.param_type || finding.param_type);
  return `${storey} · ${axis} · ${member} · ${param}`;
}

function findingHeadline(finding: PlanFindingCard): string {
  if (
    finding.verdict === "insufficient"
    || finding.verdict === "unaligned_summary"
    || finding.severity === "insufficient"
  ) {
    return "资料不足，无法判定。";
  }
  const member = finding.member_id_norm || "";
  const param = paramLabel(finding.param_type);
  const plan = formatValue(finding.plan_value);
  const drawing = formatValue(finding.drawing_value);
  const named = member ? ` ${member}` : "";
  if (finding.weaker_side === "plan" || finding.verdict === "plan_issue") {
    return `方案${named} ${param} ${plan} 弱于图纸 ${drawing}`;
  }
  if (finding.weaker_side === "drawing" || finding.verdict === "drawing_stronger") {
    return `方案${named} ${param} ${plan} 强于图纸 ${drawing}（方案更保守）`;
  }
  if (finding.status === "missing_in_plan") {
    return `方案未写${named} ${param}（图纸 ${drawing}）`;
  }
  if (finding.status === "missing_in_drawing") {
    return `图纸侧没有可对的${named} ${param}。资料不足，无法判定。`;
  }
  if (finding.status === "deviation") {
    return `方案${named} ${param} ${plan} 弱于图纸 ${drawing}`;
  }
  if (finding.status === "consistent" || finding.verdict === "aligned") {
    return `方案${named} ${param} ${plan} 与图纸 ${drawing}对齐`;
  }
  return finding.note || `${member} ${param}`.trim();
}

export function PlanFindingList({ findings }: { findings: PlanFindingCard[] }) {
  const { planActiveFindingId } = useApp();
  if (!findings.length) return null;
  return (
    <div className="cdm-plan-findings" aria-label="核对结果">
      {findings.map((finding) => {
        const status = statusOf(String(finding.status));
        const severity = severityOf(finding);
        const planQuote = finding.plan_ref?.quote || "";
        const drawingId = finding.locate?.drawing_id || finding.ground_ref?.drawing_id || "";
        const query = finding.locate?.highlight_query || finding.member_id_norm || "";
        const planWeaker = finding.weaker_side === "plan" || finding.verdict === "plan_issue";
        return (
          <article
            key={finding.finding_id}
            className="cdm-plan-finding"
            data-status={status}
            data-severity={severity}
            data-active={finding.finding_id === planActiveFindingId}
            data-finding-id={finding.finding_id}
            role="button"
            tabIndex={0}
            onClick={() => void activatePlanFinding(finding)}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                void activatePlanFinding(finding);
              }
            }}
          >
            <header>
              <span className="cdm-plan-badge" data-severity={severity}>
                {SEVERITY_LABEL[severity]}
              </span>
              <span className="cdm-plan-badge" data-status={status}>
                {STATUS_LABEL[status]}
              </span>
              <strong>{findingHeadline(finding)}</strong>
            </header>
            <div className="cdm-plan-finding-pair">
              <div className="cdm-plan-finding-side" data-weaker={planWeaker ? "true" : undefined}>
                <small>方案</small>
                <span>{formatValue(finding.plan_value)}</span>
              </div>
              <div className="cdm-plan-finding-side">
                <small>图纸</small>
                <span>{formatValue(finding.drawing_value)}</span>
              </div>
            </div>
            <p className="cdm-plan-finding-align">对齐 {formatAlign(finding)}</p>
            <div className="cdm-plan-finding-refs">
              <button
                type="button"
                className="cdm-plan-ref"
                disabled={!query && !drawingId}
                onClick={(event) => {
                  event.stopPropagation();
                  void showFindingOnSheet(finding);
                }}
              >
                图纸侧 {drawingId || "本页"} · {query || "无号"}
              </button>
              <button
                type="button"
                className="cdm-plan-ref"
                disabled={!planQuote && !finding.plan_ref?.section_path}
                onClick={(event) => {
                  event.stopPropagation();
                  focusPlanQuote({
                    sectionPath: finding.plan_ref?.section_path,
                    quote: planQuote,
                    findingId: finding.finding_id,
                  });
                }}
              >
                方案侧 {finding.plan_ref?.section_path || "原文"}
              </button>
            </div>
            {finding.note ? <p className="cdm-plan-summary">{finding.note}</p> : null}
            {planQuote ? <blockquote className="cdm-plan-quote">{planQuote}</blockquote> : null}
          </article>
        );
      })}
    </div>
  );
}
