export type EnvelopeStatus = "ok" | "empty" | "blocked" | "error";

export type ToolCardState = "running" | EnvelopeStatus;

export type ParsedEnvelope = {
  status: EnvelopeStatus;
  rawStatus: string;
  summary: string;
  capabilityId: string;
  errorCode: string;
  recoveryHint: string;
  data: Record<string, unknown> | null;
  dataPreview: string | null;
  countsLine: string;
  /** Envelope-level warnings. Not under data: _ui_data drops the key. */
  warnings: string[];
  /** The result names a next page to read. */
  nextPage: boolean;
};

const GROUND_PREVIEW_KEYS = [
  "label",
  "family",
  "orientation",
  "direction",
  "spacing",
  "unit",
  "mark",
  "section_mm",
  "value",
  "source_text",
  "fact_kind",
  "object_type",
  "fact_ref",
  "drawing_id",
  "member_kind",
  "annotation_id",
  "kind",
  "bbox",
  "position",
  "position_key",
] as const;

export function formatSelectionHitLines(data: Record<string, unknown> | null | undefined): string[] {
  if (!data) return [];
  const hits = Array.isArray(data.hits) ? data.hits : [];
  const lines: string[] = [];
  for (const item of hits) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const hit = item as Record<string, unknown>;
    const source = String(hit.source || "");
    const revision = String(hit.object_revision_ref || "").trim();
    const previewRaw = hit.preview;
    const preview = previewRaw && typeof previewRaw === "object" && !Array.isArray(previewRaw)
      ? previewRaw as Record<string, unknown>
      : null;
    const isGround = source === "ground_fact" || (!revision && source !== "ledger" && source !== "compiler_preview");
    if (isGround) {
      const kind = String(preview?.object_type || preview?.fact_kind || hit.mapped_type || "ground");
      if (!preview || Object.keys(preview).length === 0) {
        lines.push(`Ground ${kind} 命中，但 preview 为空，无法展示轴号/参数`);
        continue;
      }
      const fields: string[] = [];
      for (const key of GROUND_PREVIEW_KEYS) {
        const value = preview[key];
        if (value == null || value === "") continue;
        fields.push(`${key}=${formatPreviewValue(value)}`);
      }
      lines.push(
        fields.length
          ? `Ground ${kind}（无参数卡）：${fields.join(" · ")}`
          : `Ground ${kind} 命中，preview 无已知字段`,
      );
      continue;
    }
    if (revision) {
      lines.push(`ledger ${String(hit.mapped_type || "object")}：${revision}`);
    }
  }
  return lines;
}

function formatPreviewValue(value: unknown): string {
  if (Array.isArray(value)) return value.map((item) => String(item)).join(",");
  if (value && typeof value === "object") return JSON.stringify(value);
  return String(value);
}

const DATA_PREVIEW_MAX = 1200;
const ARGS_PREVIEW_MAX = 800;

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function extractJsonObject(text: string): Record<string, unknown> | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  try {
    const direct = JSON.parse(trimmed) as unknown;
    if (direct && typeof direct === "object" && !Array.isArray(direct)) {
      return direct as Record<string, unknown>;
    }
  } catch {
    /* renderEnvelope prefixes summary / recovery_hint */
  }
  // The JSON starts its own line; a brace inside the summary must not be taken as its start.
  const lineStart = trimmed.indexOf("\n{");
  for (const start of [lineStart < 0 ? -1 : lineStart + 1, trimmed.indexOf("{")]) {
    if (start < 0) continue;
    try {
      const parsed = JSON.parse(trimmed.slice(start)) as unknown;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>;
      }
    } catch {
      /* next candidate */
    }
  }
  return null;
}

export function isToolEnvelope(row: Record<string, unknown>): boolean {
  return typeof row.status === "string"
    && typeof row.summary === "string"
    && ("capability_id" in row || "data" in row || "error" in row || "ok" in row);
}

export function mapEnvelopeStatus(row: Record<string, unknown>): EnvelopeStatus {
  const status = String(row.status ?? "").trim().toLowerCase();
  if (status === "empty") return "empty";
  if (status === "blocked" || status === "unavailable") return "blocked";
  if (status === "error") return "error";
  const data = asRecord(row.data);
  const inner = String(data.status ?? data.view_status ?? "").trim().toLowerCase();
  if (inner === "blocked" || inner === "unavailable") return "blocked";
  const display = typeof data.display_state === "string" ? data.display_state.trim().toLowerCase() : "";
  if (display === "blocked" || display === "unavailable") return "blocked";
  if (status === "ok" || status === "truncated" || status === "accepted") return "ok";
  if (row.ok === false) return "error";
  return "ok";
}

export function compactJson(value: unknown, max = DATA_PREVIEW_MAX): string {
  const text = JSON.stringify(value ?? null, null, 2);
  if (text.length <= max) return text;
  return `${text.slice(0, max)}\n…`;
}

export function compactArgs(argsRaw: string): string | null {
  const trimmed = argsRaw.trim();
  if (!trimmed) return null;
  try {
    return compactJson(JSON.parse(trimmed) as unknown, ARGS_PREVIEW_MAX);
  } catch {
    return trimmed.length <= ARGS_PREVIEW_MAX ? trimmed : `${trimmed.slice(0, ARGS_PREVIEW_MAX)}\n…`;
  }
}

/** page.next (column / slab extractors), data.page.next_offset (plan.read) or data.next_page. */
function hasNextPage(row: Record<string, unknown>): boolean {
  const data = asRecord(row.data);
  const page = asRecord(data.page);
  return [asRecord(row.page).next, page.next_offset, page.next_page, data.next_page]
    .some((value) => value != null && value !== "" && value !== false);
}

/** What a truncated result left out: a page still to read, or more than was listed. */
function truncatedLabel(nextPage: boolean): string {
  return nextPage ? "还有下一页" : "还有更多";
}

export function parseToolEnvelope(output: string | null): ParsedEnvelope | null {
  if (!output || !output.trim()) return null;
  const row = extractJsonObject(output);
  if (!row || !isToolEnvelope(row)) return null;
  const error = asRecord(row.error);
  const counts = asRecord(row.counts);
  const status = mapEnvelopeStatus(row);
  const hasCounts = typeof counts.returned === "number" || typeof counts.total === "number";
  const data = row.data == null ? null : asRecord(row.data);
  const nextPage = hasNextPage(row);
  return {
    status,
    rawStatus: String(row.status ?? status),
    summary: String(row.summary ?? "").trim(),
    capabilityId: canonicalCapabilityId(String(row.capability_id ?? "")),
    errorCode: String(error.code ?? "").trim(),
    recoveryHint: String(error.recovery_hint ?? "").trim(),
    data,
    dataPreview: row.data == null ? null : compactJson(row.data),
    countsLine: hasCounts
      ? `${String(counts.returned ?? "–")}/${String(counts.total ?? "–")}${
        counts.truncated === true ? ` · ${truncatedLabel(nextPage)}` : ""
      }`
      : "",
    warnings: (Array.isArray(row.warnings) ? row.warnings : [])
      .map((item) => String(item).trim())
      .filter(Boolean),
    nextPage,
  };
}

const PLAN_CAPABILITIES = new Set([
  "plan.list",
  "plan.read",
  "plan.sections",
  "plan.search",
  "plan.cross_check",
  "review.full_plan_against_drawings",
  "review.drawing_evidence_for_plan",
  "plan.annotate_review",
  "ui.show_plan_check",
]);

export const PLAN_EMPTY_COPY = "方案未写该内容";
export const PLAN_IMAGES_UNCHECKED_COPY = "方案文字未写，图片内容未核对";
export const PLAN_TEXT_UNSEARCHED_COPY = "方案正文未查全，不能据此说方案未写";
export const PLAN_NOT_RECONCILED_COPY = "未做对账";
export const PLAN_NO_PARAMS_COPY = "未做对账：方案没有抽出可对账的参数，请改用审查流程";
export const PLAN_CHECK_NOT_OPENED_COPY = "未做对账：方案没有抽出可核对的参数，核对区未打开";
export const PAGE_PAST_END_COPY = "已翻到末尾，本页没有内容";
/** Empty results of plan-side tools that are not "the plan text does not say it". */
export const NOT_IN_PLAN_TEXT_EMPTY_COPY: Readonly<Record<string, string>> = {
  "plan.list": "尚未上传施工方案",
  "plan.sections": "方案没有可识别的章节",
  "review.drawing_evidence_for_plan": "按所给条件没有找到图纸证据",
  "review.full_plan_against_drawings": "按所给条件没有比对结果",
};

/** How many items a paged call's filters left; an empty page while some are left lies past the end. */
const FILTERED_TOTAL: Readonly<Record<string, (data: Record<string, unknown>) => unknown>> = {
  "plan.read": (data) => asRecord(data.page).total,
  "review.drawing_evidence_for_plan": (data) => asRecord(data.source_counts).drawing_candidates_filtered,
  "review.full_plan_against_drawings": (data) => asRecord(data.summary_counts).total,
};

/**
 * An empty plan.search says "未写" only after the whole plan text was searched; embedded pictures stay unchecked.
 * A cross-check that reconciled nothing says so: param_count is the plan's parameter total, and a plan-check
 * refusal carries summary_counts but no display_state (no pane was opened). A page past the end, the plan list,
 * the section tree and the drawing-side review tools never say "未写".
 */
function planEmptyCopy(capabilityId: string, data: Record<string, unknown> | null | undefined): string {
  if (capabilityId === "plan.cross_check") {
    const params = data?.param_count;
    if (typeof params !== "number") return PLAN_NOT_RECONCILED_COPY;
    return params > 0 ? `未做对账：所给构件/参数类型没有方案参数（方案共 ${params} 条参数）` : PLAN_NO_PARAMS_COPY;
  }
  if (capabilityId === "ui.show_plan_check") {
    return data && "summary_counts" in data && !("display_state" in data)
      ? PLAN_CHECK_NOT_OPENED_COPY
      : PLAN_NOT_RECONCILED_COPY;
  }
  const left = Object.hasOwn(FILTERED_TOTAL, capabilityId) ? FILTERED_TOTAL[capabilityId](asRecord(data)) : 0;
  if (typeof left === "number" && left > 0) return PAGE_PAST_END_COPY;
  if (Object.hasOwn(NOT_IN_PLAN_TEXT_EMPTY_COPY, capabilityId)) return NOT_IN_PLAN_TEXT_EMPTY_COPY[capabilityId];
  const coverage = asRecord(data?.reading_coverage);
  if (capabilityId !== "plan.search" || !Object.keys(coverage).length) return PLAN_EMPTY_COPY;
  if (coverage.body_text !== "searched") return PLAN_TEXT_UNSEARCHED_COPY;
  return coverage.embedded_media_count ? PLAN_IMAGES_UNCHECKED_COPY : PLAN_EMPTY_COPY;
}

function asObjectList(data: Record<string, unknown> | null | undefined, keys: string[]): Record<string, unknown>[] {
  if (!data) return [];
  for (const key of keys) {
    const raw = data[key];
    if (!Array.isArray(raw)) continue;
    return raw.filter((item): item is Record<string, unknown> => (
      Boolean(item) && typeof item === "object" && !Array.isArray(item)
    ));
  }
  return [];
}

function formatPlanValue(value: unknown): string {
  if (value == null || value === "") return "";
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const rec = value as Record<string, unknown>;
    const unit = rec.unit ? ` ${String(rec.unit)}` : "";
    const norm = rec.norm;
    if (Array.isArray(norm)) return `${norm.join("×")}${unit}`.trim();
    if (norm && typeof norm === "object") {
      const joined = Object.values(norm as Record<string, unknown>).filter((item) => item != null && item !== "").join("/");
      if (joined) return `${joined}${unit}`.trim();
    }
    if (norm != null && norm !== "") return `${String(norm)}${unit}`.trim();
    if (rec.raw != null && rec.raw !== "") return `${String(rec.raw)}${unit}`.trim();
  }
  if (Array.isArray(value)) return value.map((item) => String(item)).join(",");
  return String(value);
}

function formatPlanAnchor(sectionPath: unknown, quote: unknown): string {
  const path = String(sectionPath ?? "").trim();
  const text = String(quote ?? "").trim();
  if (path && text) return `${path} 「${text}」`;
  if (path) return path;
  if (text) return `「${text}」`;
  return "";
}

/** Same words as the plan-check panel (display/PlanFindingList.tsx), so card and panel agree. */
const PARAM_LABELS: Readonly<Record<string, string>> = {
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
  prop_step: "立杆步距",
  design_load: "设计荷载",
  monitor_threshold: "监测阈值",
};

const CHECK_STATUS_LABELS: Readonly<Record<string, string>> = {
  consistent: "一致",
  deviation: "偏差",
  missing_in_drawing: "图缺",
  missing_in_plan: "方案缺",
};

const PARSE_STATUS_LABELS: Readonly<Record<string, string>> = {
  ok: "已解析",
  partial: "部分解析",
  failed: "解析失败",
};

function planClause(row: Record<string, unknown>): string {
  return [String(row.member_id_norm || "").trim(), labelOf(PARAM_LABELS, row.param_type)].filter(Boolean).join(" ");
}

/** A cross-check that ran but returned no cards (no P0/P1, or all filtered out) shows its tally. */
function crossCheckTally(counts: unknown): string {
  const rec = asRecord(counts);
  const parts = Object.entries(CHECK_STATUS_LABELS)
    .map(([key, label]) => [label, Number(rec[key] ?? 0)] as const)
    .filter(([, count]) => count > 0);
  const total = parts.reduce((sum, [, count]) => sum + count, 0);
  return [`对账 ${total} 条`, ...parts.map(([label, count]) => `${label} ${count}`)].join(" · ");
}

/** Structured plan.* lines: clause + quote + section_path. Never emit fact_ref. */
export function formatPlanHitLines(
  capabilityId: string,
  data: Record<string, unknown> | null | undefined,
): string[] {
  if (!data) return [];
  if (capabilityId === "plan.search") {
    return asObjectList(data, ["hits", "items"]).map((hit) => {
      const clause = planClause(hit);
      const quote = String(hit.quote || "").trim();
      const anchor = formatPlanAnchor(hit.section_path, quote);
      if (!quote) return clause ? `${clause}：${PLAN_EMPTY_COPY}` : PLAN_EMPTY_COPY;
      const line = clause ? `${clause} · ${anchor}` : anchor;
      return hit.images_after === true ? `${line}（后接未转写图片）` : line;
    });
  }
  if (capabilityId === "plan.sections") {
    return asObjectList(data, ["sections", "items"]).map((section) => {
      const path = String(section.path || "").trim();
      const title = String(section.title || "").trim();
      const count = section.param_count != null && section.param_count !== ""
        ? `${section.param_count} 条参数`
        : "";
      return [path, title, count].filter(Boolean).join(" ");
    });
  }
  if (capabilityId === "plan.read") {
    return asObjectList(data, ["chunks", "items"]).map((chunk) => {
      const section = String(chunk.section_path || "").trim();
      const text = String(chunk.text || "").trim();
      return [section, text ? `「${text}」` : ""].filter(Boolean).join(" ") || PLAN_EMPTY_COPY;
    });
  }
  if (capabilityId === "plan.list") {
    return asObjectList(data, ["documents", "items"]).map((doc) => {
      const name = String(doc.original_name || doc.title || doc.stored_name || doc.inbox_entry_id || "").trim();
      const status = labelOf(PARSE_STATUS_LABELS, doc.parse_status);
      const count = doc.param_count != null && doc.param_count !== "" ? `${doc.param_count} 条参数` : "";
      return [name, status, count].filter(Boolean).join(" · ");
    });
  }
  if (capabilityId === "plan.cross_check") {
    const lines = asObjectList(data, ["findings", "items"]).map((finding) => {
      const clause = planClause(finding);
      const status = String(finding.status || "").trim();
      const planVal = formatPlanValue(finding.plan_value);
      const planRef = finding.plan_ref && typeof finding.plan_ref === "object" && !Array.isArray(finding.plan_ref)
        ? finding.plan_ref as Record<string, unknown>
        : {};
      const quote = String(planRef.quote || "").trim();
      const anchor = formatPlanAnchor(planRef.section_path, quote);
      const bits = [clause, labelOf(CHECK_STATUS_LABELS, status), planVal ? `方案 ${planVal}` : ""].filter(Boolean);
      if (!quote && (status === "missing_in_plan" || !planVal)) bits.push(PLAN_EMPTY_COPY);
      else if (anchor) bits.push(anchor);
      return bits.join(" · ") || PLAN_EMPTY_COPY;
    });
    return lines.length || !Array.isArray(data.finding_ids) ? lines : [crossCheckTally(data.summary_counts)];
  }
  if (capabilityId === "review.full_plan_against_drawings") {
    return asObjectList(data, ["findings", "items"]).map((finding) => {
      const property = String(finding.property || "").trim();
      const classification = String(
        finding.provisional_classification || finding.classification || "",
      ).trim();
      const priority = String(finding.priority || "").trim();
      return [priority, property, classification, "模型终审"].filter(Boolean).join(" · ");
    });
  }
  if (capabilityId === "review.drawing_evidence_for_plan") {
    return asObjectList(data, ["drawing_evidence", "items"]).map((fact) => {
      const property = String(fact.property || "").trim();
      const value = formatPlanValue(fact.value);
      const raw = String(fact.raw_text || "").trim();
      return [property, value, raw ? `图纸「${raw}」` : ""].filter(Boolean).join(" · ");
    });
  }
  if (capabilityId === "plan.annotate_review") {
    const name = String(data.stored_name || "").trim();
    const count = data.annotation_count != null && data.annotation_count !== ""
      ? `${data.annotation_count} 条批注`
      : "";
    return [[name, count].filter(Boolean).join(" · ") || "批注副本已生成"];
  }
  if (capabilityId === "ui.show_plan_check") {
    const findings = formatPlanHitLines("plan.cross_check", data);
    if (findings.length || !("display_state" in data)) return findings;
    const display = data.display_state && typeof data.display_state === "object" && !Array.isArray(data.display_state)
      ? data.display_state as Record<string, unknown>
      : {};
    const name = String(data.original_name || data.plan_filename || data.stored_name || "").trim();
    const count = display.finding_count;
    const bits = [name, count != null && count !== "" ? `${count} 条核对` : ""].filter(Boolean);
    return bits.length ? [bits.join(" · ")] : [];
  }
  return [];
}

const REVIEW_CAPABILITIES = new Set([
  "review.findings.record",
  "review.findings.list",
  "ui.reveal_findings",
  "ui.catalog.documents",
  "plan.locate",
]);

export const REVIEW_EMPTY_COPY: Readonly<Record<string, string>> = {
  "review.findings.record": "没有记录或撤回问题",
  "review.findings.list": "暂无已记录的审查问题",
  "ui.reveal_findings": "没有可标出的问题",
  "ui.catalog.documents": "尚未上传施工方案",
  "plan.locate": "图纸中未找到候选证据",
};

const SEVERITY_LABELS: Readonly<Record<string, string>> = {
  critical: "严重",
  high: "高",
  medium: "中",
  low: "低",
};

const CATEGORY_LABELS: Readonly<Record<string, string>> = {
  drawing_conflict: "与图纸冲突",
  missing_in_plan: "图纸要求方案未写",
  scope_mismatch: "适用范围不符",
  plan_internal: "方案内部矛盾",
  needs_confirmation: "证据不足，需人工确认",
};

const REASON_LABELS: Readonly<Record<string, string>> = {
  quote_not_found: "方案原文未找到",
  evidence_unresolved: "图纸证据无法定位",
  duplicate_in_call: "与本次调用中的另一条重复",
  not_found: "问题库中没有这条问题",
  withdrawn: "问题已撤回",
  no_evidence_on_drawing: "这张图上没有它的证据",
  frontend_not_connected: "界面未连接",
};

const WARNING_LABELS: Readonly<Record<string, string>> = {
  frontend_not_connected: REASON_LABELS.frontend_not_connected,
  quote_not_found: REASON_LABELS.quote_not_found,
  evidence_unresolved: REASON_LABELS.evidence_unresolved,
  duplicate_in_call: REASON_LABELS.duplicate_in_call,
  renderer_unavailable: "界面无法显示这张图",
  unknown_region: "图纸区域未知",
  embedded_images_not_transcribed_by_plan_read: "方案中的图片未转写，本次只读了文字和表格",
  some_annotations_unmatched: "部分批注没对上方案原文",
  parse_failed: "方案解析失败",
  partial_not_found: "部分引用在图纸事实中找不到",
  result_size_truncated: "结果超出返回上限，已截短",
};

const WARNING_TAG = /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+：/;
const CODE_TOKEN = /(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9_])/g;
const FOCUS_FALLBACK = /^focus_finding_id 不在本次标注中，改为聚焦全部框/;

/**
 * Card text of a warning. A `code：说明` warning already explains itself after its tag; other known
 * codes read in Chinese wherever they appear; unknown codes stay as they are.
 */
export function warningText(warning: string): string {
  if (FOCUS_FALLBACK.test(warning)) return "指定聚焦的问题不在本次标注中，已改为聚焦全部框";
  const explained = warning.replace(WARNING_TAG, "").trim();
  if (explained !== warning && explained) return explained;
  return warning.replace(CODE_TOKEN, (code) => WARNING_LABELS[code] ?? code);
}

const INTAKE_LABELS: Readonly<Record<string, string>> = {
  ingested: "已入库",
  pending: "入库中",
  failed: "入库失败",
};

const MATCH_LABELS: Readonly<Record<string, string>> = {
  term: "术语命中",
  literal: "原文命中",
};

const PLAN_TEXT_MAX = 40;

function labelOf(labels: Readonly<Record<string, string>>, value: unknown): string {
  const key = String(value ?? "").trim();
  return labels[key] ?? key;
}

function textOf(...values: unknown[]): string {
  return values.map((value) => String(value ?? "").trim()).filter(Boolean).join(" ");
}

function listLength(value: unknown): number {
  return Array.isArray(value) ? value.length : 0;
}

function clip(text: string, max = PLAN_TEXT_MAX): string {
  return text.length <= max ? text : `${text.slice(0, max)}…`;
}

function severityTally(
  rows: Record<string, unknown>[],
  counts?: unknown,
): { total: number; text: string } {
  const root = asRecord(counts);
  const explicit = [root.by_severity, root.severity, root.severities, root]
    .map(asRecord)
    .find((rec) => Object.keys(SEVERITY_LABELS).some((key) => typeof rec[key] === "number"));
  let total = 0;
  const parts: string[] = [];
  for (const [key, label] of Object.entries(SEVERITY_LABELS)) {
    const count = explicit ? Number(explicit[key] ?? 0) : rows.filter((row) => row.severity === key).length;
    if (!(count > 0)) continue;
    total += count;
    parts.push(`${label} ${count}`);
  }
  return { total: explicit ? total : rows.length, text: parts.join(" · ") };
}

function findingHead(row: Record<string, unknown>): string {
  const severity = labelOf(SEVERITY_LABELS, row.severity);
  return textOf(severity ? `[${severity}]` : "", row.label || row.title || row.finding_id);
}

/** "06/33 水池处…" when the row names its sheet number, else "6D8D4 水池处…". */
function sheetLabel(row: Record<string, unknown>): string {
  return textOf(String(row.drawing_number ?? "").trim() || row.drawing_id, row.drawing_title);
}

function evidenceDrawings(evidence: unknown): string {
  const labels = new Map<string, string>();
  for (const item of Array.isArray(evidence) ? evidence : []) {
    const rec = asRecord(item);
    const id = String(rec.drawing_id ?? "").trim();
    if (id && !labels.has(id)) labels.set(id, sheetLabel(rec));
  }
  return [...labels.values()].join("、");
}

function undeliveredReason(data: Record<string, unknown>, warnings: readonly string[]): string | null {
  const state = data.display_state;
  const reason = String(data.reason_code ?? "").trim();
  const blocked = typeof state === "string"
    ? state === "blocked" || state === "unavailable"
    : asRecord(state).delivered === false || reason === "frontend_not_connected";
  if (!blocked) return null;
  return labelOf(REASON_LABELS, reason || warnings.find((item) => item in REASON_LABELS) || "");
}

function formatRecordLines(data: Record<string, unknown>): string[] {
  const recorded = asObjectList(data, ["recorded"]);
  const rejected = asObjectList(data, ["rejected"]);
  const withdrawn = listLength(data.withdrawn);
  if (!recorded.length && !rejected.length && !withdrawn) return [];
  const head = [`记录 ${recorded.length} 条`];
  if (rejected.length) head.push(`拒绝 ${rejected.length} 条`);
  if (withdrawn) head.push(`撤回 ${withdrawn} 条`);
  const tally = severityTally(recorded).text;
  if (tally) head.push(tally);
  if (typeof data.open_count === "number") head.push(`未关闭共 ${data.open_count} 条`);
  const lines = [head.join(" · ")];
  for (const row of recorded) {
    const numbers = asRecord(row.drawing_numbers);
    const drawings = (Array.isArray(row.drawing_ids) ? row.drawing_ids : [])
      .map((id) => String(numbers[String(id)] ?? "").trim() || String(id))
      .join("、");
    const unresolved = typeof row.unresolved_count === "number"
      ? row.unresolved_count
      : listLength(row.unresolved_handles);
    lines.push([findingHead(row), drawings, unresolved > 0 ? `${unresolved} 个引用未定位` : ""]
      .filter(Boolean).join(" · "));
  }
  for (const row of rejected) {
    const which = typeof row.index === "number" ? `第 ${row.index + 1} 条` : "一条";
    lines.push(`${which}未记录：${labelOf(REASON_LABELS, row.reason) || "原因未说明"}`);
  }
  return lines;
}

function formatFindingListLines(data: Record<string, unknown>): string[] {
  const findings = asObjectList(data, ["findings", "items"]);
  if (!findings.length) return [];
  const tally = severityTally(findings, data.counts);
  const lines = [[`共 ${tally.total} 条`, tally.text].filter(Boolean).join(" · ")];
  for (const row of findings) {
    lines.push([
      findingHead(row),
      labelOf(CATEGORY_LABELS, row.category),
      evidenceDrawings(row.evidence),
      row.status === "withdrawn" ? "已撤回" : "",
    ].filter(Boolean).join(" · "));
  }
  return lines;
}

function formatRevealLines(data: Record<string, unknown>, warnings: readonly string[]): string[] {
  const revealed = asObjectList(data, ["revealed"]);
  const skipped = asObjectList(data, ["skipped"]);
  const reason = undeliveredReason(data, warnings);
  if (reason === null && !revealed.length && !skipped.length) return [];
  const drawing = sheetLabel(data);
  const outcome = reason === null
    ? `标出 ${revealed.length} 处`
    : `未送达：${reason || "原因未说明"}，问题已在库中`;
  const lines = [[drawing ? `图纸 ${drawing}` : "", outcome].filter(Boolean).join(" · ")];
  for (const row of revealed) {
    const boxes = Number(row.box_count ?? 0);
    lines.push([findingHead(row), boxes > 0 ? `${boxes} 个框` : ""].filter(Boolean).join(" · "));
  }
  lines.push(...skippedLines(skipped));
  return lines;
}

/** "跳过 2 条问题：这张图上没有它的证据": one line per reason, labels when a row has one, never a finding_id. */
function skippedLines(rows: Record<string, unknown>[]): string[] {
  const byReason = new Map<string, { labels: string[]; unnamed: number }>();
  for (const row of rows) {
    const reason = labelOf(REASON_LABELS, row.reason) || "原因未说明";
    const group = byReason.get(reason) ?? { labels: [], unnamed: 0 };
    const label = String(row.label ?? "").trim();
    if (label) group.labels.push(label);
    else group.unnamed += 1;
    byReason.set(reason, group);
  }
  return [...byReason].map(([reason, { labels, unnamed }]) => (
    `跳过 ${[...labels, unnamed ? `${unnamed} 条问题` : ""].filter(Boolean).join("、")}：${reason}`
  ));
}

function formatDocumentLines(data: Record<string, unknown>): string[] {
  const plans = asObjectList(data, ["plans"]);
  const sheets = Number(asRecord(data.drawing_set).sheet_count ?? 0);
  const sheetText = sheets > 0 ? `图纸 ${sheets} 张` : "";
  if (!plans.length) {
    return sheetText ? [`${REVIEW_EMPTY_COPY["ui.catalog.documents"]} · ${sheetText}`] : [];
  }
  const ingested = plans.filter((row) => row.intake_status === "ingested").length;
  const lines = [[`方案文件 ${plans.length} 份`, `已入库 ${ingested} 份`, sheetText].filter(Boolean).join(" · ")];
  for (const row of plans) {
    const status = labelOf(INTAKE_LABELS, row.intake_status);
    const error = String(row.intake_error ?? "").trim();
    const images = Number(row.image_count ?? 0);
    lines.push([
      String(row.original_name || row.title || row.stored_name || row.inbox_entry_id || "").trim(),
      error ? `${status || "入库失败"}：${error}` : status,
      Number(row.section_count) > 0 ? `${String(row.section_count)} 节` : "",
      Number(row.table_count) > 0 ? `${String(row.table_count)} 个表格` : "",
      images > 0 && row.images_transcribed !== true ? `${images} 张图片未转写` : "",
    ].filter(Boolean).join(" · "));
  }
  return lines;
}

function formatLocateLines(data: Record<string, unknown>): string[] {
  const candidates = asObjectList(data, ["candidates", "items"]);
  if (!candidates.length) return [];
  const plan = asRecord(data.plan);
  const anchor = formatPlanAnchor(plan.section ?? plan.section_path, clip(String(plan.text ?? "").trim()));
  const lines = [[`候选图纸 ${candidates.length} 处`, anchor ? `方案 ${anchor}` : ""].filter(Boolean).join(" · ")];
  for (const row of candidates) {
    const raw = String(row.raw_text ?? "").trim();
    lines.push([
      sheetLabel(row),
      String(row.property ?? "").trim(),
      formatPlanValue(row.value),
      raw ? `图纸「${raw}」` : "",
      labelOf(MATCH_LABELS, row.match),
    ].filter(Boolean).join(" · "));
  }
  return lines;
}

/** Review-findings, reveal, document-catalog and plan.locate lines. Never emit fact_ref or coordinates. */
export function formatReviewLines(
  capabilityId: string,
  data: Record<string, unknown> | null | undefined,
  warnings: readonly string[] = [],
): string[] {
  if (!data) return [];
  if (capabilityId === "review.findings.record") return formatRecordLines(data);
  if (capabilityId === "review.findings.list") return formatFindingListLines(data);
  if (capabilityId === "ui.reveal_findings") return formatRevealLines(data, warnings);
  if (capabilityId === "ui.catalog.documents") return formatDocumentLines(data);
  if (capabilityId === "plan.locate") return formatLocateLines(data);
  return [];
}

/**
 * drawing_id → formal sheet number pairs a review result states. Only these
 * four capabilities fill drawing_number(s) from the sheet catalog; elsewhere
 * the field often holds the drawing id itself.
 */
export function sheetNumbersFromEnvelope(parsed: ParsedEnvelope | null): Array<[string, string]> {
  const data = parsed?.data;
  if (!data) return [];
  if (parsed.capabilityId === "review.findings.record") {
    return asObjectList(data, ["recorded"]).flatMap((row) =>
      Object.entries(asRecord(row.drawing_numbers)).flatMap(([id, value]): Array<[string, string]> => {
        const number = String(value ?? "").trim();
        return id && number && number !== id ? [[id, number]] : [];
      }));
  }
  const rows =
    parsed.capabilityId === "ui.reveal_findings"
      ? [data]
      : parsed.capabilityId === "plan.locate"
        ? asObjectList(data, ["candidates", "items"])
        : parsed.capabilityId === "review.findings.list"
          ? asObjectList(data, ["findings", "items"]).flatMap((row) => asObjectList(row, ["evidence"]))
          : [];
  return rows.flatMap((row): Array<[string, string]> => {
    const id = String(row.drawing_id ?? "").trim();
    const number = String(row.drawing_number ?? "").trim();
    return id && number && number !== id ? [[id, number]] : [];
  });
}

const EXTRACT_NAMES: Readonly<Record<string, string>> = {
  "extract.annotation_extractor": "标注文字",
  "extract.annotation_object_end": "标注指向构件",
  "extract.area_note_extractor": "面积说明",
  "extract.axis_extractor": "轴线（旧版）",
  "extract.axis_grid": "轴网",
  "extract.beam_extractor": "梁",
  "extract.block_census_extractor": "图块统计",
  "extract.column_extractor": "柱",
  "extract.column_schedule_table": "柱表",
  "extract.dimension_extractor": "尺寸标注",
  "extract.door_extractor": "门",
  "extract.door_window_schedule_extractor": "门窗表",
  "extract.index_bubble": "索引符号",
  "extract.index_crossref": "索引对照",
  "extract.legend": "图例",
  "extract.level_elevation": "标高",
  "extract.line_bucket_extractor": "线型分组",
  "extract.opening_sill_height": "洞口窗台高",
  "extract.opening_symbol_extractor": "洞口符号",
  "extract.parser_pack_ground": "解析包入库",
  "extract.pingfa_beam_mark": "平法梁标注",
  "extract.region_extractor": "图框区域",
  "extract.section_index_reconcile": "剖切索引对图",
  "extract.sheet_census": "图纸目录",
  "extract.slab_extractor": "板",
  "extract.storey_elevation_system": "层高对照",
  "extract.storey_height": "层高",
  "extract.structure_schedule_row_extractor": "结构表格行",
  "extract.structure_specialist_ground": "结构专项候选",
  "extract.structure_wall_band_extractor": "结构墙带",
  "extract.table_extractor": "表格",
  "extract.title_block_extractor": "图签",
  "extract.vertical_system": "竖向体系",
  "extract.wall_leaf_extractor": "墙线",
  "extract.window_extractor": "窗",
};

const TOOL_TITLES: Readonly<Record<string, string>> = {
  "plan.list": "方案清单",
  "plan.sections": "方案目录",
  "plan.read": "阅读方案",
  "plan.search": "方案检索",
  "plan.locate": "方案对应图纸",
  "plan.cross_check": "方案参数核对",
  "plan.annotate_review": "生成批注版",
  "plan.intake": "方案入库",
  "review.full_plan_against_drawings": "全方案对图审查",
  "review.drawing_evidence_for_plan": "方案相关图纸证据",
  "review.findings.record": "记录审查问题",
  "review.findings.list": "审查问题列表",
  "ui.catalog.documents": "已上传资料",
  "ui.catalog.sheets": "图纸清单",
  "ui.catalog.regions": "图纸区域",
  "ui.show_sheet": "打开图纸",
  "ui.show_scene": "打开三维",
  "ui.show_plan_check": "显示方案核对",
  "ui.state.get": "界面状态",
  "ui.selection.resolve": "解析选中图元",
  "ui.reset_view": "复位视图",
  "ui.rotate_view": "旋转视图",
  "ui.set_display_mode": "切换显示模式",
  "ui.reveal_findings": "图上标出问题",
  "ground.query": "图纸事实查询",
  "ground.search_text": "图纸文字检索",
  "ground.expand": "展开图纸事实",
  "compute.measure_distance": "测量距离",
  "compute.ground_index": "重建图纸索引",
  "deterministic.compute.geometry": "几何计算",
  "deterministic.compute.atomic_faces": "原子面计算",
  "deterministic.compute.rectilinear_cells": "矩形单元计算",
  "governance.validate": "规则校验",
  "workspace.compose": "组装构件草稿",
  "view.2d.descriptor": "视图：二维就绪",
  "view.3d.readiness": "视图：三维就绪",
  "view.answer.citations": "视图：回答引用",
  "view.draft.preview": "视图：草稿预览",
  "view.evidence.trace": "视图：证据追溯",
  "view.export.request": "视图：导出",
  "view.governance.summary": "视图：治理摘要",
  "view.object.browse": "视图：构件浏览",
  "view.object.card": "视图：构件卡片",
  "view.object.documents": "视图：构件文档",
  "view.object.properties": "视图：构件属性",
  "view.object.relations": "视图：构件关系",
  "view.render.request": "视图：渲染",
  "view.render.scene": "视图：三维场景",
  "view.sheet.render": "视图：图纸渲染",
  ...Object.fromEntries(Object.entries(EXTRACT_NAMES).map(([id, name]) => [id, `图纸提取：${name}`])),
  run_code: "运行代码",
  bash: "终端命令",
  pwsh: "终端命令",
  read: "读取文件",
  read_image: "查看图片",
  write: "写入文件",
  edit: "编辑文件",
  str_replace_editor: "编辑文件",
  grep: "文本搜索",
  glob: "查找文件",
  web_fetch: "读取网页",
  web_search: "网络搜索",
  todo_write: "更新待办",
  ask_user_question: "询问用户",
  skill: "调用技能",
  subagent: "子任务",
  subagent_fork: "子任务",
  send_message: "发送消息",
  list_agents: "子任务列表",
  interrupt_agent: "中断子任务",
  job_list: "后台任务列表",
  job_output: "后台任务输出",
  job_kill: "结束后台任务",
  workflow: "工作流",
  ralph: "循环执行",
  create_goal: "设定目标",
  get_goal: "查看目标",
  update_goal: "更新目标",
  exit_plan_mode: "结束规划",
};

const FAMILY_TITLES: ReadonlyArray<readonly [prefix: string, title: string]> = [
  ["extract.", "图纸提取"],
  ["view.", "视图"],
  ["ui.", "界面操作"],
  ["plan.", "方案工具"],
  ["review.", "审查工具"],
  ["ground.", "图纸事实"],
  ["compute.", "计算"],
  ["deterministic.", "计算"],
  ["governance.", "规则校验"],
  ["workspace.", "构件草稿"],
];

/** Same rule as cad-tools sanitizeToolName; DSH transcripts and rendered envelopes carry this form. */
export function toolWireName(name: string): string {
  return String(name ?? "").replace(/[^A-Za-z0-9_-]/g, "_");
}

const KNOWN_BY_WIRE_NAME = new Map(
  [...PLAN_CAPABILITIES, ...REVIEW_CAPABILITIES, ...Object.keys(TOOL_TITLES)]
    .map((id) => [toolWireName(id), id] as const),
);

/** Dotted id for known capabilities (wire `a_b_c` and legacy `a__b` forms too); any other name passes through. */
export function canonicalCapabilityId(name: string): string {
  const trimmed = String(name ?? "").trim();
  return KNOWN_BY_WIRE_NAME.get(toolWireName(trimmed))
    ?? KNOWN_BY_WIRE_NAME.get(toolWireName(trimmed.replace(/__/g, ".")))
    ?? trimmed;
}

/** Chinese card title. Unknown tools get their family name or 工具调用 — never the raw id. */
export function toolTitle(name: string): string {
  const id = canonicalCapabilityId(name);
  if (Object.hasOwn(TOOL_TITLES, id)) return TOOL_TITLES[id];
  const legacy = id.replace(/__/g, ".");
  const family = FAMILY_TITLES.find(([prefix]) => (
    legacy.startsWith(prefix) || legacy.startsWith(toolWireName(prefix))
  ));
  return family?.[1] ?? "工具调用";
}

export function emptyCopyFor(name: string): string {
  const capabilityId = canonicalCapabilityId(name);
  if (PLAN_CAPABILITIES.has(capabilityId)) return planEmptyCopy(capabilityId, null);
  return REVIEW_EMPTY_COPY[capabilityId] ?? "";
}

/** Collapsed-row text while a call runs, for tools whose arguments hold no telling string. */
export function summarizeToolArgs(name: string, argsRaw: string): string {
  let args: Record<string, unknown>;
  try {
    args = asRecord(JSON.parse(argsRaw) as unknown);
  } catch {
    return "";
  }
  const capabilityId = canonicalCapabilityId(name);
  if (capabilityId === "review.findings.record") {
    const findings = listLength(args.findings);
    const withdraw = listLength(args.withdraw_finding_ids);
    return [findings ? `记录 ${findings} 条` : "", withdraw ? `撤回 ${withdraw} 条` : ""].filter(Boolean).join(" · ");
  }
  if (capabilityId === "ui.reveal_findings") {
    const findings = listLength(args.finding_ids);
    return [args.drawing_id ? `图纸 ${String(args.drawing_id)}` : "", findings ? `${findings} 条问题` : ""]
      .filter(Boolean).join(" · ");
  }
  return "";
}

const ERROR_CODE_LABELS: Readonly<Record<string, string>> = {
  invalid_args: "参数不合法",
  not_found: "未找到",
  scope_denied: "超出可用范围",
  precondition_missing: "前置条件未就绪",
  not_enabled: "工具未启用",
  not_authorized: "未获授权",
  repeated_identical_call: "重复的相同调用",
  result_size_exceeded: "结果超出大小上限",
  timeout: "超时",
  internal: "内部错误",
};

export function errorCodeLabel(code: string): string {
  return labelOf(ERROR_CODE_LABELS, code);
}

export function formatEnvelopeOut(parsed: ParsedEnvelope): string {
  const resolveLines = parsed.capabilityId === "ui.selection.resolve"
    ? formatSelectionHitLines(parsed.data)
    : [];
  const planLines = PLAN_CAPABILITIES.has(parsed.capabilityId)
    ? formatPlanHitLines(parsed.capabilityId, parsed.data)
    : [];
  const reviewLines = REVIEW_CAPABILITIES.has(parsed.capabilityId)
    ? formatReviewLines(parsed.capabilityId, parsed.data, parsed.warnings)
    : [];
  const body = [...resolveLines, ...planLines, ...reviewLines].join("\n");
  const lines: string[] = [];
  if (parsed.errorCode) lines.push(errorCodeLabel(parsed.errorCode));
  if (parsed.recoveryHint) lines.push(parsed.recoveryHint);
  // An ok envelope carries its caveat here, not in error.recovery_hint. Without
  // this the resolve branch below prints hits and nothing says they are stand-ins.
  // A warning the body already says in words (reveal's undelivered reason) is not repeated.
  lines.push(...parsed.warnings.map(warningText).filter((text) => !body.includes(text)));
  if (parsed.countsLine) lines.push(parsed.countsLine);
  const reviewEmpty = REVIEW_CAPABILITIES.has(parsed.capabilityId) && parsed.status !== "error"
    ? REVIEW_EMPTY_COPY[parsed.capabilityId]
    : "";
  // A failed search or read looked at nothing, so "方案未写" would be false; a failed check still did not reconcile.
  const planEmpty = PLAN_CAPABILITIES.has(parsed.capabilityId)
    && (parsed.status !== "error" || parsed.capabilityId === "plan.cross_check" || parsed.capabilityId === "ui.show_plan_check")
    ? [planEmptyCopy(parsed.capabilityId, parsed.data)]
    : [];
  if (resolveLines.length) lines.push(...resolveLines);
  else if (planLines.length) lines.push(...planLines);
  else if (reviewLines.length) lines.push(...reviewLines);
  else if (PLAN_CAPABILITIES.has(parsed.capabilityId)) lines.push(...planEmpty);
  else if (reviewEmpty) lines.push(reviewEmpty);
  else if (parsed.dataPreview) lines.push(parsed.dataPreview);
  else if (parsed.status === "empty") lines.push("（空）");
  return lines.join("\n");
}

/** Collapsed tool-card title: prefer structured ground preview over backend summary. */
export function resolveCardSummary(parsed: ParsedEnvelope | null, fallback = ""): string {
  if (!parsed) return fallback;
  if (parsed.capabilityId === "ui.selection.resolve") {
    const hits = Array.isArray(parsed.data?.hits) ? parsed.data.hits : [];
    const roleOf = (hit: unknown): string =>
      hit && typeof hit === "object" && !Array.isArray(hit)
        ? String((hit as Record<string, unknown>).role ?? "")
        : "";
    // A resolver that marks roles at all marks every hit, so a hit without one
    // came from somewhere else and must not become a second primary candidate.
    const roled = hits.some((hit) => roleOf(hit));
    const primary = roled ? hits.filter((hit) => roleOf(hit) === "primary") : hits;
    if (roled && !primary.length && hits.length) {
      // The handle matched nothing and these are its neighbours. Naming one of
      // them here would answer a question the payload deliberately left open,
      // so the title states the miss and the hits stay in the expanded body.
      return `未命中所指对象・${hits.length} 个邻近命中`;
    }
    const line = formatSelectionHitLines({ ...parsed.data, hits: primary })[0];
    if (line) return line;
  }
  if (parsed && PLAN_CAPABILITIES.has(parsed.capabilityId)) {
    const line = formatPlanHitLines(parsed.capabilityId, parsed.data)[0];
    if (line) return line;
    return planEmptyCopy(parsed.capabilityId, parsed.data);
  }
  if (REVIEW_CAPABILITIES.has(parsed.capabilityId)) {
    const line = formatReviewLines(parsed.capabilityId, parsed.data, parsed.warnings)[0];
    if (line) return line;
    if (parsed.status === "empty") return REVIEW_EMPTY_COPY[parsed.capabilityId];
  }
  return parsed.summary || fallback;
}

export function resolveToolCardState(
  output: string | null,
  eventError: boolean,
): Exclude<ToolCardState, "running"> {
  const parsed = parseToolEnvelope(output);
  if (parsed) return parsed.status;
  return eventError ? "error" : "ok";
}

const STATUS_CHIP_LABELS: Readonly<Record<string, string>> = {
  ok: "完成",
  accepted: "已送达",
  empty: "无结果",
  blocked: "受阻",
  unavailable: "不可用",
  error: "出错",
};

/** Chip text for a raw envelope / card status; a truncated page is not a failure. */
export function statusChipLabel(status: string, parsed: ParsedEnvelope | null = null): string {
  const key = status.trim().toLowerCase();
  if (key === "truncated") return truncatedLabel(parsed?.nextPage === true);
  return STATUS_CHIP_LABELS[key] ?? status;
}
