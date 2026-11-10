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
  const start = trimmed.indexOf("{");
  if (start < 0) return null;
  try {
    const parsed = JSON.parse(trimmed.slice(start)) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  } catch {
    return null;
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

export function parseToolEnvelope(output: string | null): ParsedEnvelope | null {
  if (!output || !output.trim()) return null;
  const row = extractJsonObject(output);
  if (!row || !isToolEnvelope(row)) return null;
  const error = asRecord(row.error);
  const counts = asRecord(row.counts);
  const status = mapEnvelopeStatus(row);
  const hasCounts = typeof counts.returned === "number" || typeof counts.total === "number";
  const data = row.data == null ? null : asRecord(row.data);
  return {
    status,
    rawStatus: String(row.status ?? status),
    summary: String(row.summary ?? "").trim(),
    capabilityId: String(row.capability_id ?? "").trim(),
    errorCode: String(error.code ?? "").trim(),
    recoveryHint: String(error.recovery_hint ?? "").trim(),
    data,
    dataPreview: row.data == null ? null : compactJson(row.data),
    countsLine: hasCounts
      ? `${String(counts.returned ?? "–")}/${String(counts.total ?? "–")}${counts.truncated === true ? " truncated" : ""}`
      : "",
    warnings: (Array.isArray(row.warnings) ? row.warnings : [])
      .map((item) => String(item).trim())
      .filter(Boolean),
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

function planClause(row: Record<string, unknown>): string {
  return [String(row.member_id_norm || "").trim(), String(row.param_type || "").trim()].filter(Boolean).join(" ");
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
      return clause ? `${clause} · ${anchor}` : anchor;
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
      const status = String(doc.parse_status || "").trim();
      const count = doc.param_count != null && doc.param_count !== "" ? `${doc.param_count} 条参数` : "";
      return [name, status, count].filter(Boolean).join(" · ");
    });
  }
  if (capabilityId === "plan.cross_check") {
    return asObjectList(data, ["findings", "items"]).map((finding) => {
      const clause = planClause(finding);
      const status = String(finding.status || "").trim();
      const planVal = formatPlanValue(finding.plan_value);
      const planRef = finding.plan_ref && typeof finding.plan_ref === "object" && !Array.isArray(finding.plan_ref)
        ? finding.plan_ref as Record<string, unknown>
        : {};
      const quote = String(planRef.quote || "").trim();
      const anchor = formatPlanAnchor(planRef.section_path, quote);
      const bits = [clause, status, planVal ? `方案 ${planVal}` : ""].filter(Boolean);
      if (!quote && (status === "missing_in_plan" || !planVal)) bits.push(PLAN_EMPTY_COPY);
      else if (anchor) bits.push(anchor);
      return bits.join(" · ") || PLAN_EMPTY_COPY;
    });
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
    if (findings.length) return findings;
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

export function formatEnvelopeOut(parsed: ParsedEnvelope): string {
  const lines: string[] = [];
  if (parsed.errorCode) lines.push(parsed.errorCode);
  if (parsed.recoveryHint) lines.push(parsed.recoveryHint);
  // An ok envelope carries its caveat here, not in error.recovery_hint. Without
  // this the resolve branch below prints hits and nothing says they are stand-ins.
  lines.push(...parsed.warnings);
  if (parsed.countsLine) lines.push(parsed.countsLine);
  const resolveLines = parsed.capabilityId === "ui.selection.resolve"
    ? formatSelectionHitLines(parsed.data)
    : [];
  const planLines = PLAN_CAPABILITIES.has(parsed.capabilityId)
    ? formatPlanHitLines(parsed.capabilityId, parsed.data)
    : [];
  if (resolveLines.length) lines.push(...resolveLines);
  else if (planLines.length) lines.push(...planLines);
  else if (PLAN_CAPABILITIES.has(parsed.capabilityId)) lines.push(PLAN_EMPTY_COPY);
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
    return PLAN_EMPTY_COPY;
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
