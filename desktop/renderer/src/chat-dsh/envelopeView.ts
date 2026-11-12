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
      const factKind = String(preview.fact_kind ?? "");
      if (Object.hasOwn(MEMBER_LINES, factKind)) {
        lines.push(...MEMBER_LINES[factKind](preview));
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

/**
 * Column and slab facts a click lands on (ui.selection.resolve previews) as Chinese
 * lines: a head line, then indented detail lines. Other Ground hits keep the generic
 * key=value line. The extractor cards below share the label tables and helpers.
 */
const MEMBER_LINES: Readonly<Record<string, (preview: Record<string, unknown>) => string[]>> = {
  column_instance: columnHitLines,
  schedule_row: scheduleRowHitLines,
  slab_panel: panelHitLines,
  slab_instance: markedSlabHitLines,
  slab_field: slabNotesHitLines,
};

const SCHEDULE_AGREEMENT_LABELS: Readonly<Record<string, string>> = {
  agree: "柱表一致",
  conflict: "与柱表不一致",
  partial: "与柱表部分一致",
  no_schedule: "柱表无对应行",
  mark_alias_conflict: "柱表里柱号写法不同",
  not_compared: "未与柱表比对",
};

const SECTION_STATUS_LABELS: Readonly<Record<string, string>> = {
  detail_scale_outline: "按大样比例量取",
  unit_unresolved: "图纸比例未定",
  size_out_of_range: "尺寸超出常见范围",
};

const GRID_STATUS_LABELS: Readonly<Record<string, string>> = {
  no_axes: "本图没有轴网",
  axes_unlabeled: "轴线没有轴号",
  off_grid: "不在轴线交点上",
  partial: "只对上一个方向的轴线",
};

const COLUMN_FLAG_LABELS: Readonly<Record<string, string>> = {
  enlarged_section_detail: "截面取自放大大样",
  enlarged_section_rotated: "大样与平面方向不同",
  outline_size_out_of_range: "轮廓尺寸超出常见范围",
  outline_from_line_loop: "轮廓由散线围成",
  elevation_range_unparsed: "标高段未解析",
};

/** Where a slab value was read. */
const SLAB_BASIS_LABELS: Readonly<Record<string, string>> = {
  sheet_note_default: "图纸默认说明",
  sheet_note_exception: "图纸例外条款",
  sheet_exception: "图纸例外条款",
  local_text: "区格内标注",
  conflict: "说法冲突",
  missing: "未取值",
};

/** Why a slab value is missing. */
const SLAB_VALUE_REASONS: Readonly<Record<string, string>> = {
  classification_unresolved: "区格未定，未套用说明",
  only_scoped_clauses: "说明只给了分区的值",
  no_clause: "说明未写",
  local_texts_disagree: "区格内标注不一致",
  exceptions_disagree: "例外条款说法不一",
  not_stated: "图上未写",
  bottom_or_thickness_missing: "缺板底标高或板厚，推算不出",
};

const SLAB_QUANTITY_LABELS: Readonly<Record<string, string>> = {
  thickness_mm: "板厚",
  top_elevation_m: "板面标高",
};

const VOID_REASON_LABELS: Readonly<Record<string, string>> = {
  h_zero: "标注 h=0",
  hole_symbol: "洞口符号",
  stair: "楼梯",
  shaft_label: "井道标注",
};

const UNRESOLVED_PANEL_LABELS: Readonly<Record<string, string>> = {
  no_cues: "没有板筋、板厚标注或洞口迹象",
  conflicting_cues: "既有洞口迹象又有底筋或板厚标注",
  top_bar_only: "只有面筋穿过",
  near_strip_width: "宽 600–700 mm，可能是宽梁",
  oblique_piece: "边上有短斜线，区格划分不确定",
};

/** Marked-slab value statuses worth a note; "stated" needs none. */
const MARKED_STATUS_LABELS: Readonly<Record<string, string>> = {
  corroborated: "多处一致",
  derived: "推算",
};

const EXCEPTION_BINDING_LABELS: Readonly<Record<string, string>> = {
  scope_unlocated: "范围未在本图标出",
  axis_range_unlocated: "轴线范围在本图定位不到",
};

const PANEL_CLASSES = [["slab", "板"], ["void", "无板"], ["unresolved", "未定"]] as const;

/** " · " between the parts that say something. */
function joined(...parts: unknown[]): string {
  return parts
    .filter((part) => part != null && part !== false)
    .map((part) => String(part).trim())
    .filter(Boolean)
    .join(" · ");
}

function detailLine(text: string): string {
  return text ? `  ${text}` : "";
}

function present(value: unknown): boolean {
  return value != null && value !== "" && !(Array.isArray(value) && value.length === 0);
}

function textList(value: unknown): string[] {
  return (Array.isArray(value) ? value : []).map((item) => String(item ?? "").trim()).filter(Boolean);
}

function quoted(texts: string[]): string {
  return texts.map((text) => `「${text}」`).join("");
}

function ownLabel(labels: Readonly<Record<string, string>>, value: unknown): string {
  const key = String(value ?? "");
  return Object.hasOwn(labels, key) ? labels[key] : "";
}

/** 120.0 → "120"; a range [22.5, 23] → "22.5～23". */
function numText(value: unknown): string {
  if (Array.isArray(value)) return value.map(numText).filter(Boolean).join("～");
  if (typeof value === "number" && Number.isFinite(value)) return String(Number(value.toFixed(3)));
  return String(value ?? "").trim();
}

/** Elevations in metres to three decimals, as drawings write them (4.150, -3.100). */
function levelText(value: unknown): string {
  if (Array.isArray(value)) return value.map(levelText).filter(Boolean).join("～");
  if (typeof value === "number" && Number.isFinite(value)) return value.toFixed(3);
  return String(value ?? "").trim();
}

/** [8085, 3000] or "8085x3000" → "8085×3000"; "D600" as it stands. */
function sizeText(value: unknown): string {
  if (Array.isArray(value)) return value.map(numText).filter(Boolean).join("×");
  return String(value ?? "").trim().replace(/(\d)\s*[xX]\s*(?=\d)/g, "$1×");
}

const CAD_CODE = /%%(\d{3}|[cdpuo%])/gi;
const CAD_SYMBOLS: Readonly<Record<string, string>> = { c: "Φ", d: "°", p: "±", u: "", o: "", "%": "%" };

/** AutoCAD %% control codes as the symbols they draw, the way plan.locate reads them ("16%%13925" → "16Φ25"). */
function cadText(value: unknown): string {
  return String(value ?? "").replace(CAD_CODE, (_match, code: string) => (
    /\d/.test(code) ? "Φ" : CAD_SYMBOLS[code.toLowerCase()] ?? ""
  ));
}

function sheetOf(row: Record<string, unknown>): string {
  return String(row.formal_number || row.drawing_id || "").trim();
}

function lowConfidence(value: unknown): string {
  return value === "low" ? "低置信度" : "";
}

function sectionText(section: unknown, status: unknown): string {
  const size = sizeText(section);
  const note = ownLabel(SECTION_STATUS_LABELS, status);
  if (size) return `截面 ${size}${note ? `（${note}）` : ""}`;
  return note ? `截面未读出（${note}）` : "";
}

function gridText(grid: unknown, offset: unknown, status: unknown): string {
  if (!grid) {
    const note = ownLabel(GRID_STATUS_LABELS, status);
    return note ? `轴网未定位（${note}）` : "";
  }
  const [dx, dy] = Array.isArray(offset) ? offset.map(Number) : [0, 0];
  return `轴网 ${String(grid)}${dx || dy ? `（偏心 x ${numText(dx)}、y ${numText(dy)}）` : ""}`;
}

function voidText(reasons: string[]): string {
  return `无板：${reasons.map((reason) => ownLabel(VOID_REASON_LABELS, reason) || reason).join("、") || "原因未说明"}`;
}

function unresolvedText(reason: unknown): string {
  return `未定：${ownLabel(UNRESOLVED_PANEL_LABELS, reason) || String(reason || "原因未说明")}`;
}

function panelTally(counts: unknown): string {
  const record = asRecord(counts);
  const parts = PANEL_CLASSES
    .filter(([key]) => Number(record[key] ?? 0) > 0)
    .map(([key, label]) => `${label} ${String(record[key])}`);
  return parts.length ? `区格 ${parts.join("、")}` : "";
}

/** "top_elevation_m: only_scoped_clauses" → "板面标高（说明只给了分区的值）". */
function missingDefault(text: string): string {
  const [quantity, reason = ""] = text.split(/\s*[:：]\s*/, 2);
  const why = ownLabel(SLAB_VALUE_REASONS, reason) || reason;
  return `${ownLabel(SLAB_QUANTITY_LABELS, quantity) || quantity}${why ? `（${why}）` : ""}`;
}

/** "P6：外墙…抗渗等级P6" → "P6「外墙…抗渗等级P6」". */
function conflictSide(text: string): string {
  const at = text.indexOf("：");
  return at > 0 ? `${text.slice(0, at)}「${text.slice(at + 1)}」` : text;
}

function columnHitLines(preview: Record<string, unknown>): string[] {
  const notes = textList(preview.notes);
  const flags = textList(preview.flags).map((flag) => ownLabel(COLUMN_FLAG_LABELS, flag) || flag);
  return [
    joined(
      preview.label || "柱",
      sheetOf(preview),
      sectionText(preview.section, preview.section_status),
      gridText(preview.grid, preview.grid_offset_mm, preview.grid_status),
      preview.elevation_range && `标高段 ${String(preview.elevation_range)}`,
      ownLabel(SCHEDULE_AGREEMENT_LABELS, preview.schedule_agreement),
      preview.mark_state === "ambiguous" && "柱号归属有歧义",
      lowConfidence(preview.confidence_class),
    ),
    detailLine(notes.length ? `附注：${notes.join("；")}` : ""),
    detailLine(flags.length ? `读图提示：${flags.join("、")}` : ""),
  ].filter(Boolean);
}

function scheduleRowHitLines(preview: Record<string, unknown>): string[] {
  const relation = preview.linked_via === "member_mark"
    ? "同柱号的其他标高段"
    : preview.linked_via === "column_instance"
      ? preview.relation === "undetermined" ? "所点柱的柱表行（标高关系未定）" : "所点柱所在标高段"
      : "";
  return [joined(
    String(preview.label || `柱表 ${String(preview.mark ?? "")}`),
    sheetOf(preview),
    preview.elevation_range && `标高 ${String(preview.elevation_range)}`,
    sectionText(preview.section, ""),
    preview.rebar_text && `配筋 ${cadText(preview.rebar_text)}`,
    relation,
  )];
}

function panelQuantity(preview: Record<string, unknown>, name: string, format: (value: unknown) => string): string {
  const label = SLAB_QUANTITY_LABELS[name];
  const basis = preview[`${name}_basis`];
  if (present(preview[name])) {
    const source = ownLabel(SLAB_BASIS_LABELS, basis);
    return `${label} ${format(preview[name])}${source ? `（${source}）` : ""}`;
  }
  const reason = String(preview[`${name}_reason`] ?? "");
  if (!basis || basis === "not_applicable" || reason === "classification_unresolved") return "";
  const why = ownLabel(SLAB_VALUE_REASONS, reason) || ownLabel(SLAB_BASIS_LABELS, basis);
  const range = preview[`${name}_range`];
  return present(range) ? `${label} ${format(range)}（${why}）` : `${label}未取（${why}）`;
}

function panelHitLines(preview: Record<string, unknown>): string[] {
  const state = preview.classification;
  const quantities: [string, (value: unknown) => string][] = [["thickness_mm", numText], ["top_elevation_m", levelText]];
  const lines = [joined(
    preview.label || "板区格",
    sheetOf(preview),
    state === "void" && voidText(textList(preview.void_reasons)),
    state === "unresolved" && unresolvedText(preview.unresolved_reason),
    ...quantities.map(([name, format]) => panelQuantity(preview, name, format)),
    state !== "unresolved" && lowConfidence(preview.confidence_class),
  )];
  for (const [name] of quantities) {
    const raw = String(preview[`${name}_raw`] ?? "").trim();
    if (raw) lines.push(detailLine(`${SLAB_QUANTITY_LABELS[name]}原文「${raw}」`));
    const pending = textList(preview[`${name}_pending`]);
    if (pending.length) lines.push(detailLine(`${SLAB_QUANTITY_LABELS[name]}待定例外：${pending.join("；")}`));
  }
  const bottom = textList(preview.rebar_bottom);
  const top = textList(preview.rebar_top);
  lines.push(detailLine(joined(
    sizeText(preview.size_mm) && `尺寸 ${sizeText(preview.size_mm)}`,
    present(preview.area_m2) && `面积 ${numText(preview.area_m2)} m²`,
    bottom.length > 0 && `底筋 ${bottom.join("、")}`,
    top.length > 0 && `面筋 ${top.join("、")}`,
  )));
  const texts = textList(preview.local_texts);
  if (texts.length) lines.push(detailLine(`区格内文字${quoted(texts)}`));
  return lines.filter(Boolean);
}

const MARKED_QUANTITIES: [string, string, (value: unknown) => string][] = [
  ["thickness_mm", "板厚", numText],
  ["bottom_elevation_m", "板底标高", levelText],
  ["top_elevation_m", "板面标高", levelText],
  ["concrete", "混凝土等级", numText],
  ["impermeability", "抗渗等级", numText],
];

function markedSlabHitLines(preview: Record<string, unknown>): string[] {
  const values: string[] = [];
  const conflicts: string[] = [];
  const missing: string[] = [];
  for (const [name, label, format] of MARKED_QUANTITIES) {
    const status = preview[`${name}_status`];
    if (status === "conflict") {
      values.push(`${label} 冲突`);
      const sides = textList(preview[`${name}_conflicts`]).map(conflictSide);
      if (sides.length) conflicts.push(detailLine(`${label}冲突：${sides.join("／")}`));
    } else if (status === "missing") {
      missing.push(label);
    } else if (present(preview[name])) {
      const note = ownLabel(MARKED_STATUS_LABELS, status);
      values.push(`${label} ${format(preview[name])}${note ? `（${note}）` : ""}`);
    }
  }
  const markedOn = String(preview.source_formal_number || preview.source_drawing_id || "").trim();
  const occurrences = textList(preview.occurrences);
  const recognised = preview.matched_by === "same_axis_relative_outline" ? "（本图按同轴网位置的同形轮廓认出）" : "";
  return [
    joined(
      preview.label || "编号板",
      `${sheetOf(preview)}${markedOn ? `（编号注在 ${markedOn}）` : ""}`,
      ...values,
      missing.length > 0 && `未读到${missing.join("、")}`,
      lowConfidence(preview.confidence_class),
    ),
    ...conflicts,
    detailLine(joined(
      occurrences.length > 0 && `出现在 ${occurrences.join("、")}${recognised}`,
      preview.grid && `轴网 ${String(preview.grid)}`,
      sizeText(preview.size_mm) && `尺寸 ${sizeText(preview.size_mm)}`,
    )),
  ].filter(Boolean);
}

function slabNotesHitLines(preview: Record<string, unknown>): string[] {
  const lines = [joined(
    preview.label || "板说明",
    [sheetOf(preview), String(preview.view_title ?? "").trim()].filter(Boolean).join(" "),
    present(preview.default_thickness_mm) && `默认板厚 ${numText(preview.default_thickness_mm)}`,
    present(preview.default_top_elevation_m) && `默认板面标高 ${levelText(preview.default_top_elevation_m)}`,
    panelTally(preview.panel_counts),
  )];
  for (const [name, label] of [["default_thickness_mm", "板厚"], ["default_top_elevation_m", "板面标高"]]) {
    const raw = String(preview[`${name}_raw`] ?? "").trim();
    if (raw) lines.push(detailLine(`${label}原文「${raw}」`));
  }
  const exceptions = textList(preview.exceptions);
  if (exceptions.length) lines.push(detailLine(`例外：${exceptions.join("；")}`));
  const missing = textList(preview.missing).map(missingDefault);
  if (missing.length) lines.push(detailLine(`未给默认值：${missing.join("；")}`));
  return lines;
}

/** The extractors' item cards, by fact_ref prefix; type rows carry no fact_ref. */
const EXTRACT_LINES: Readonly<Record<string, (data: Record<string, unknown>) => string[]>> = {
  "extract.slab_extractor": (data) => {
    const defaults = asRecord(data.card_defaults);
    return asObjectList(data, ["items"]).flatMap((item) => {
      const ref = String(item.fact_ref ?? "");
      if (ref.startsWith("ground.slab-field:")) return slabFieldItemLines(item);
      if (ref.startsWith("ground.slab-panel:")) return slabPanelItemLines(item, defaults);
      if (ref.startsWith("ground.slab-instance:")) return markedSlabItemLines(item);
      if (ref.startsWith(CROSS_VALUE_REF)) return crossValueLines(item);
      return [];
    });
  },
  "extract.column_extractor": (data) => asObjectList(data, ["items"]).flatMap((item) => {
    const ref = String(item.fact_ref ?? "");
    if (ref.startsWith("ground.column-instance:")) return columnItemLines(item);
    if (ref.startsWith("ground.schedule-row:")) return [scheduleItemLine(item, "柱表"), ...assistedLevelLines(item)];
    if (ref.startsWith(CROSS_VALUE_REF)) return crossValueLines(item);
    if (!ref && data.result_kind === "types") return [scheduleItemLine(item, "柱"), ...assistedLevelLines(item)];
    return [];
  }),
  "extract.structure_wall_band_extractor": (data) => [
    ...asObjectList(data, ["items"]).map(wallItemLine),
    ...asObjectList(data, ["table_rows"]).map(wallItemLine),
  ],
};

/** A shear-wall item: its member, size and run, and whether code verified the model's reading (模型识别·已核对 / 待核对). */
function wallItemLine(item: Record<string, unknown>): string {
  const place = (value: unknown) => String(asRecord(value).grid ?? "").trim();
  const run = [place(item.run_start), place(item.run_end)].filter(Boolean);
  return joined(
    `${String(item.category ?? "")} ${String(item.mark ?? "")}`.trim(),
    String(item.drawing ?? "").trim(),
    present(item.thickness_mm) && `墙厚 ${numText(item.thickness_mm)}`,
    present(item.size_x_mm) && present(item.size_y_mm) && `截面 ${numText(item.size_x_mm)}×${numText(item.size_y_mm)}`,
    present(item.shape) && String(item.shape),
    run.length === 2 ? `${run[0]}～${run[1]}` : present(item.grid) && `${String(item.grid)} 附近`,
    item.model_check === "一致" && "与规则墙厚带一致",
    String(item.verification_label ?? "").trim(),
  );
}

const CROSS_VALUE_REF = "ground.cross-sheet-value:";
const CROSS_VALUE_LABEL = "跨图取值";
/** Unsettled attributes named on the gaps line; the rest are counted. */
const GAPS_SHOWN = 3;

/**
 * A value an extractor took from other drawings (an entry of data.cross_sheet_values, a fact_refs card, a
 * drawing-evidence card): its text names the drawings it was read from; a conflict gives no value and lists
 * every statement with its drawing.
 */
function crossValueLines(entry: Record<string, unknown>): string[] {
  const conflict = entry.status === "conflict";
  const subjects = textList(entry.subjects);
  const total = Number(entry.subjects_total ?? subjects.length);
  const head = joined(
    CROSS_VALUE_LABEL,
    entry.subject,
    String(entry.text ?? ""),
    !conflict && present(entry.also_on) && `另见 ${textList(entry.also_on).join("、")}`,
    present(entry.applies_to) && `适用本页${String(entry.applies_to)}`,
    subjects.length > 0 && `用于 ${subjects[0]}${total > 1 ? ` 等 ${total} 组构件` : ""}`,
  );
  const statements = conflict ? asObjectList(entry, ["statements"]).map((item) => detailLine(joined(
    `${String(item.drawing ?? "")} ${String(item.value ?? "")}`.trim(),
    present(item.text) && `「${String(item.text)}」`,
    item.role,
    item.applies,
  ))) : [];
  return [head, ...statements, ...textList(entry.notes).map(detailLine)];
}

/** The page's cross-sheet values, then its unsettled attributes in the backend's words (never "the drawings lack it"). */
function crossSheetLines(data: Record<string, unknown>): string[] {
  const lines = asObjectList(data, ["cross_sheet_values"]).flatMap(crossValueLines);
  const gaps = asObjectList(data, ["gaps"]);
  if (!gaps.length) return lines;
  const counted = Object.values(asRecord(asRecord(data.counts).gaps)).reduce((sum: number, count) => sum + (Number(count) || 0), 0);
  const named = gaps.slice(0, GAPS_SHOWN).map((gap) => `${String(gap.attribute ?? "")}（${String(gap.status_text ?? gap.status ?? "")}）`);
  return [...lines, `未定属性 ${counted || gaps.length} 处：${named.join("；")}${gaps.length > GAPS_SHOWN ? " 等" : ""}`];
}

/** An extractor whose assist job still runs shows what is stored; the next call shows the rest, so no countdown. */
const EXTRACT_ASSIST_RUNNING = "模型辅助判读进行中";
/** The running line says it; the warning's words are for the agent. */
const EXTRACT_COVERED_WARNING = /^模型判读正在后台进行（/;
const ASSISTED_LEVEL_NOTE = "模型辅助提案，不是图纸事实";
const LEVEL_END_LABELS: Readonly<Record<string, string>> = { lower: "下端", upper: "上端" };
const ELEVATION_KIND_LABELS: Readonly<Record<string, string>> = { architectural: "建筑标高", structural: "结构标高" };
/** Metres within which two elevations are one (the extractor's tolerance). */
const SAME_LEVEL_M = 0.001;

/**
 * A named level end the model proposed a value for: never without the caveat, its kind always said. One a column
 * card lists through its schedule row says so and is set beside the card's own end; values a row or a type gives
 * by axis range are said by range, not as a disagreement.
 */
function assistedLevelLines(item: Record<string, unknown>): string[] {
  const endLabel = (level: Record<string, unknown>) => ownLabel(LEVEL_END_LABELS, level.end);
  const end = (level: Record<string, unknown>) => `${endLabel(level)}「${String(level.name ?? "").trim()}」`;
  const kind = (level: Record<string, unknown>) => ownLabel(ELEVATION_KIND_LABELS, level.elevation_kind) || "性质未说明";
  const against = (level: Record<string, unknown>) => {
    if (!present(level.card_end_m) || !present(level.value_m)) return "";
    return Math.abs(Number(level.card_end_m) - Number(level.value_m)) <= SAME_LEVEL_M
      ? `与本卡标高段${endLabel(level)}一致`
      : `本卡标高段${endLabel(level)}为 ${levelText(level.card_end_m)}，与柱表行这一段的${endLabel(level)}不同`;
  };
  const line = (level: Record<string, unknown>) => joined(
    present(level.schedule_row)
      ? `所属柱表行（${[String(level.schedule_row).split(":")[0], level.row_elevation].filter(present).join(" ")}）${end(level)} ${levelText(level.value_m)}`
      : `${end(level)} ${levelText(level.value_m)}`,
    kind(level),
    ASSISTED_LEVEL_NOTE,
    present(level.axes) && `${String(level.axes)} 轴`,
    present(level.zone) && `范围 ${String(level.zone)}`,
    against(level),
  );
  const groups = new Map<string, Record<string, unknown>[]>();
  for (const level of asObjectList(item, ["assisted_levels"])) {
    const key = JSON.stringify([level.end, level.name, level.schedule_row ?? null]);
    groups.set(key, [...(groups.get(key) ?? []), level]);
  }
  const shown = [...groups.values()].flatMap((levels) => (
    levels.length > 1 && levels.every((level) => present(level.axes) && !present(level.schedule_row))
      ? [joined(
        `${end(levels[0])}按轴范围分别为 ${levels.map((level) => `${String(level.axes)} 轴 ${levelText(level.value_m)} ${kind(level)}`).join("、")}`,
        ASSISTED_LEVEL_NOTE,
      )]
      : levels.map(line)
  )).map(detailLine);
  const ambiguous = asObjectList(item, ["assist_ambiguous"]).map((level) => detailLine(
    `${end(level)}：模型辅助提案不一致（${textList(level.proposals).join("／")}），未采用`,
  ));
  return [...shown, ...ambiguous];
}

const DETAIL_CHECK_LABELS: Readonly<Record<string, string>> = {
  conflict: "截面与大样不一致",
  rotated: "大样与表方向不同",
};

/**
 * Column and slab extractor items as Chinese lines in place of the JSON
 * preview; an empty result says what to try instead (data.recovery_hint).
 */
export function formatExtractLines(capabilityId: string, data: Record<string, unknown> | null | undefined): string[] {
  if (!data || !Object.hasOwn(EXTRACT_LINES, capabilityId)) return [];
  const lines = [...EXTRACT_LINES[capabilityId](data), ...crossSheetLines(data)];
  const hint = String(data.recovery_hint ?? "").trim();
  return lines.length || !hint ? lines : [hint];
}

function slabFieldItemLines(item: Record<string, unknown>): string[] {
  const lines = [joined(
    [String(item.drawing ?? ""), String(item.title ?? "")].join(" ").trim(),
    item.view && item.view !== item.title && `视图 ${String(item.view)}`,
    present(item.default_thickness_mm) && `默认板厚 ${numText(item.default_thickness_mm)}`,
    present(item.default_top_elevation_m) && `默认板面标高 ${levelText(item.default_top_elevation_m)}`,
    panelTally(item.panel_counts),
    item.panel_status && "区格未划分",
  )];
  const exceptions = asObjectList(item, ["exceptions"]).map((exception) => {
    const notes = [
      ownLabel(EXCEPTION_BINDING_LABELS, exception.binding),
      exception.applies === false ? "非结构板面标高，未套用" : "",
    ].filter(Boolean);
    return `${String(exception.text || exception.scope || "").trim()}${notes.length ? `（${notes.join("，")}）` : ""}`;
  });
  if (exceptions.length) lines.push(detailLine(`例外：${exceptions.join("；")}`));
  const missing = textList(item.missing).map(missingDefault);
  if (missing.length) lines.push(detailLine(`未给默认值：${missing.join("；")}`));
  for (const conflict of asObjectList(item, ["conflicts"])) {
    const label = ownLabel(SLAB_QUANTITY_LABELS, conflict.quantity) || String(conflict.quantity ?? "");
    lines.push(detailLine(`${label}说法冲突：${textList(conflict.values).join("／")}`));
  }
  const statements = textList(item.statements).map((text) => text.replace(/^[a-z_]+[:：]/, ""));
  if (statements.length) lines.push(detailLine(`另注：${statements.join("；")}`));
  const unparsed = textList(item.unparsed_clauses);
  if (unparsed.length) lines.push(detailLine(`未解析条款：${unparsed.join("；")}`));
  return lines;
}

function slabPanelItemLines(item: Record<string, unknown>, defaults: Record<string, unknown>): string[] {
  const state = item.classification;
  const quantity = (label: string, value: unknown, basis: unknown, format: (value: unknown) => string) => {
    if (!present(value)) return "";
    const source = ownLabel(SLAB_BASIS_LABELS, basis);
    return `${label} ${format(value)}${source ? `（${source}）` : ""}`;
  };
  const texts = textList(item.texts);
  const lines = [joined(
    `${[item.drawing, item.view].filter(Boolean).join(" ")} 区格 ${String(item.bay || "（无轴号）")}`.trim(),
    state === "void" && voidText(String(item.void_reasons ?? "").split("+").filter(Boolean)),
    state === "unresolved" && unresolvedText(item.reason),
    quantity("板厚", item.thickness_mm, item.thickness_basis ?? defaults.thickness_basis, numText),
    quantity("板面标高", item.top_elevation_m, item.top_basis ?? defaults.top_basis, levelText),
    sizeText(item.size_mm) && `尺寸 ${sizeText(item.size_mm)}`,
    item.bottom_rebar && `底筋 ${String(item.bottom_rebar)}`,
    item.top_rebar && `面筋 ${String(item.top_rebar)}`,
    texts.length > 0 && `文字${quoted(texts)}`,
    lowConfidence(item.confidence),
  )];
  if (item.pending) lines.push(detailLine(`待定例外：${String(item.pending)}`));
  const candidates = textList(item.candidates).map((text) => text.replace(
    /（([a-z_]+)）/g, (match, code: string) => (ownLabel(SLAB_BASIS_LABELS, code) ? `（${SLAB_BASIS_LABELS[code]}）` : match),
  ));
  if (candidates.length) lines.push(detailLine(`未取定，候选：${candidates.join("、")}`));
  return lines;
}

function markedSlabItemLines(item: Record<string, unknown>): string[] {
  const sheets = textList(item.occurrences).map((text) => text.split(/\s+/)[0]);
  const also = textList(item.also_marked_on);
  return [
    joined(
      `${item.slab_kind === "raft" ? "筏板" : "板"} ${String(item.mark ?? "")}`.trim(),
      item.drawing,
      ...MARKED_QUANTITIES.map(([name, label, format]) => present(item[name]) && `${label} ${format(item[name])}`),
      lowConfidence(item.confidence),
    ),
    ...textList(item.evidence).map(detailLine),
    detailLine(joined(
      sheets.length > 0 && `出现在 ${[...new Set(sheets)].join("、")}`,
      also.length > 0 && `另有同号标注在 ${also.join("、")}`,
      item.grid && `轴网 ${String(item.grid)}`,
      sizeText(item.size_mm) && `尺寸 ${sizeText(item.size_mm)}`,
      item.rebar && `配筋 ${String(item.rebar)}`,
    )),
  ].filter(Boolean);
}

function columnItemLines(item: Record<string, unknown>): string[] {
  const notes = textList(item.notes);
  const aliases = textList(item.alias_conflict);
  return [
    joined(
      `${String(item.drawing ?? "")} 柱 ${String(item.mark || "（无柱号）")}`.trim(),
      sectionText(item.section_mm, item.section_status),
      gridText(item.grid, item.offset_mm, item.grid_status),
      item.elevation && `标高段 ${String(item.elevation)}`,
      ownLabel(SCHEDULE_AGREEMENT_LABELS, item.schedule),
      item.mark_state === "ambiguous" && "柱号归属有歧义",
      lowConfidence(item.confidence),
    ),
    ...assistedLevelLines(item),
    detailLine(notes.length ? `附注：${notes.join("；")}` : ""),
    detailLine(aliases.length ? `柱号写法不同：${aliases.join("；")}` : ""),
  ].filter(Boolean);
}

function scheduleItemLine(item: Record<string, unknown>, noun: string): string {
  const sections = item.section_mm ? [item.section_mm] : textList(item.sections);
  const drawings = textList(item.drawings);
  return joined(
    `${String(item.drawing ?? "")} ${noun} ${String(item.mark ?? "")}`.trim(),
    item.elevation && `标高 ${String(item.elevation)}`,
    sections.length > 0 && `截面 ${sections.map(sizeText).join("、")}`,
    item.longitudinal && `纵筋 ${cadText(item.longitudinal)}`,
    item.stirrup && `箍筋 ${cadText(item.stirrup)}`,
    ownLabel(DETAIL_CHECK_LABELS, item.detail_check),
    drawings.length > 0 && `柱表在 ${drawings.join("、")}`,
  );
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
export const PLAN_FIGURES_UNCHECKED_COPY = "方案文字未写，图片或图形内容未核对";
export const PLAN_TRANSCRIBED_EMPTY_COPY = "方案文字和图片转写里都没有（图片转写待核对）";
export const IMAGE_TRANSCRIPT_LABEL = "图片转写·待核对";
export const FIGURE_TEXT_LABEL = "图形内文本框文字";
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
 * An empty plan.search says "未写" only after the whole plan text was searched; embedded pictures stay unchecked,
 * and so do Word figures (text boxes, charts), whose drawing no transcript covers.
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
  if (coverage.figure_counts) return PLAN_FIGURES_UNCHECKED_COPY;
  if (coverage.embedded_images === "transcribed_by_model") return PLAN_TRANSCRIBED_EMPTY_COPY;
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
    if (rec.raw != null && rec.raw !== "") {
      const raw = String(rec.raw).trim();
      return unit && raw.endsWith(unit.trim()) ? raw : `${raw}${unit}`.trim();
    }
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
      if (hit.match === "image_transcript") {
        return hit.uncertain === true
          ? `${UNCERTAIN_MARK} ${line}（${IMAGE_TRANSCRIPT_LABEL}，看不清）`
          : `${line}（${IMAGE_TRANSCRIPT_LABEL}）`;
      }
      if (hit.match === "figure_text") return `${line}（${FIGURE_TEXT_LABEL}）`;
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
    const chunks = asObjectList(data, ["chunks", "items"]).map((chunk) => {
      const section = String(chunk.section_path || "").trim();
      const text = String(chunk.text || "").trim();
      return [section, text ? `「${text}」` : ""].filter(Boolean).join(" ") || PLAN_EMPTY_COPY;
    });
    return [
      ...chunks,
      ...formatPlanImageLines(asObjectList(data, ["images"]), { transcribedOnly: true }),
      ...formatPlanFigureLines(asObjectList(data, ["figures"])),
    ];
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
      const classification = finding.provisional_classification || finding.classification;
      const sheet = cardSheet(asRecord(finding.drawing_fact).source);
      return [
        labelOf(PRIORITY_LABELS, finding.priority),
        labelOf(PROPERTY_LABELS, finding.property),
        labelOf(FINDING_CLASS_LABELS, classification),
        sheet ? `图纸 ${sheet}` : "",
        "模型终审",
      ].filter(Boolean).join(" · ");
    });
  }
  if (capabilityId === "review.drawing_evidence_for_plan") {
    return asObjectList(data, ["drawing_evidence", "items"]).map((fact) => {
      if (fact.kind === "cross_sheet_value") return crossValueLines(fact).join("\n");
      const property = labelOf(PROPERTY_LABELS, fact.property);
      const value = formatPlanValue(fact.value);
      const raw = String(fact.raw_text || "").trim();
      const sheet = cardSheet(fact.source);
      return [
        property,
        value === property ? "" : value,
        raw ? `图纸${sheet ? ` ${sheet}` : ""}「${raw}」` : "",
      ].filter(Boolean).join(" · ");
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

/**
 * Property names on drawing facts and plan claims, in the words of the backend's
 * evidence labels (cdm_ir/review/evidence_boxes.py); unknown names stay as they are.
 */
const PROPERTY_LABELS: Readonly<Record<string, string>> = {
  basic_snow_pressure: "基本雪压",
  basic_wind_pressure: "基本风压",
  concrete_admixture: "混凝土外加剂",
  construction_joint_presence: "施工缝",
  design_earthquake_group: "设计地震分组",
  detail_reference: "详图索引",
  "durability.concrete_cover": "保护层厚度",
  "durability.impermeability_grade": "抗渗等级",
  embedded_item_type: "预埋件",
  floor_live_load: "楼面活荷载",
  foundation_dimensions: "基础尺寸",
  foundation_elevation: "基础标高",
  foundation_height: "基础高度",
  foundation_reinforcement_count: "基础钢筋根数",
  foundation_reinforcement_spacing: "基础钢筋间距",
  foundation_type: "基础形式",
  "material.concrete.grade": "混凝土强度等级",
  "material.concrete_type": "混凝土类别",
  "material.reinforcement_grade": "钢筋牌号",
  "material.structural_steel_grade": "钢材牌号",
  opening_edge_reinforcement: "洞边加筋",
  opening_presence: "洞口",
  plate_thickness: "板厚",
  post_cast_strip_earliest_closure_time: "后浇带封闭时间",
  post_cast_strip_type: "后浇带做法",
  quantity: "数量",
  "reinforcement.anchorage": "钢筋锚固",
  "reinforcement.connection.method": "钢筋连接方式",
  "reinforcement.lap": "钢筋搭接",
  "reinforcement.longitudinal": "纵筋",
  "reinforcement.splice_percentage": "钢筋接头百分率",
  "reinforcement.stirrup": "箍筋",
  roof_live_load: "屋面活荷载",
  "seismic.detailing": "抗震构造",
  "seismic.grade": "抗震等级",
  seismic_fortification_category: "抗震设防类别",
  seismic_fortification_intensity: "抗震设防烈度",
  seismic_grade: "抗震等级",
  site_category: "场地类别",
  waterproof_concrete_required: "防水混凝土",
  seismic_construction_grade: "抗震构造措施等级",
  "rule.raw": "未归类条文",
  "construction.curing": "养护",
  "construction.joint": "施工缝",
  "construction.postcast_strip": "后浇带",
  "material.strength_grade": "强度等级",
  "reinforcement.joint": "钢筋接头",
  "reinforcement.dense_zone": "箍筋加密区",
  "reinforcement.seismic_grade_scope": "抗震钢筋",
  "identity.mark": "编号",
  "geometry.section": "截面",
  "geometry.thickness": "板厚",
  "geometry.top_elevation": "梁顶标高",
  "geometry.span": "跨度",
  "reinforcement.grade": "钢筋牌号",
  "scope.axis": "轴线",
  "vertical.storey_height": "层高",
  "temporary.formwork_height": "支模高度",
  "temporary.prop_spacing": "立杆间距",
  "temporary.prop_step": "立杆步距",
  "load.design": "设计荷载",
  "monitor.threshold": "监测阈值",
};

const FINDING_CLASS_LABELS: Readonly<Record<string, string>> = {
  consistent: "一致",
  direct_conflict: "直接冲突",
  missing_in_plan: "方案缺失",
  missing_in_drawing: "图纸缺失",
  scope_mismatch: "范围待核",
  scheme_internal_conflict: "方案内部矛盾",
  unresolved: "未定",
};

const PRIORITY_LABELS: Readonly<Record<string, string>> = {
  insufficient: "证据不足",
};

/** Formal number of a review card's drawing source, else its drawing id. */
function cardSheet(source: unknown): string {
  const record = asRecord(source);
  return String(record.formal_drawing_number || record.drawing_number || "").trim();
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
  absence_contradicted: "图纸上查到了所说的对象",
  pending_list_missing: "本会话还没有待记清单",
  pending_key_unknown: "清单里没有这个编号",
  pending_needs_review: "待复核项不能按编号记入",
  pending_no_anchor: "没有可引的方案原文",
  pending_recorded: "这一项已经记过",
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
  absence_contradicted: REASON_LABELS.absence_contradicted,
  duplicate_in_call: REASON_LABELS.duplicate_in_call,
  renderer_unavailable: "界面无法显示这张图",
  unknown_region: "图纸区域未知",
  embedded_images_not_transcribed_by_plan_read: "方案中的图片未转写，本次只读了文字和表格",
  contains_image_transcripts: "含模型的图片转写（图片转写·待核对），不是方案原文",
  some_annotations_unmatched: "部分批注没对上方案原文",
  parse_failed: "方案解析失败",
  partial_not_found: "部分引用在图纸事实中找不到",
  result_size_truncated: "结果超出返回上限，已截短",
};

const WARNING_TAG = /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+：/;
const CODE_TOKEN = /(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9_])/g;
const FOCUS_FALLBACK = /^focus_finding_id 不在本次标注中，改为聚焦全部框/;

/** Selection hints (`hint=<code>` and an English note) the card says in Chinese. */
const HINT_TEXTS: Readonly<Record<string, string>> = {
  ground_fact_hits_have_no_object_card: "以下是从图纸读出的事实，还没有对应的构件卡片",
  requested_handle_not_found_answer_is_the_member_under_the_click:
    "所点图元没有对应的图纸事实，给出的是点击位置所在的构件",
  requested_handle_not_found_answer_adopted_from_click_position:
    "所点图元没有对应的图纸事实，给出的是点击位置所在的轴线",
  requested_handle_not_found_hits_are_region_neighbours: "所点图元没有对应的图纸事实，下列是附近的命中",
  handle_matches_several_drawings_and_nothing_says_which:
    "这个图元在多张图上都有，调用没说是哪张，排在前面的不一定是所点的那张",
  point_requires_handle_or_bbox: "只给了点击坐标，还需要图元或框选范围",
};
/** Selection hints whose note is already Chinese: the note is the text. */
const HINTS_IN_CHINESE = new Set(["column_slab_facts_not_extracted_for_this_drawing"]);
const HINT_SEGMENT = /^hint=([a-z0-9_]+)\s*([\s\S]*)$/;

function hintText(segment: string): string | null {
  const match = HINT_SEGMENT.exec(segment);
  if (!match) return null;
  const [, code, note] = match;
  if (HINTS_IN_CHINESE.has(code) && note.trim()) return note.trim();
  return Object.hasOwn(HINT_TEXTS, code) ? HINT_TEXTS[code] : null;
}

/**
 * Card text of a warning. Known selection hints read as Chinese sentences; a `code：说明` warning
 * already explains itself after its tag; other known codes read in Chinese wherever they appear;
 * unknown codes stay as they are.
 */
export function warningText(warning: string): string {
  if (FOCUS_FALLBACK.test(warning)) return "指定聚焦的问题不在本次标注中，已改为聚焦全部框";
  const segments = warning.split(/\s+(?=hint=)/);
  const hints = segments.map(hintText);
  if (!hints.some((text) => text !== null)) return codeText(warning);
  const texts = segments.map((segment, index) => hints[index] ?? codeText(segment));
  return texts.length > 1 ? texts.map((text) => text.replace(/。$/, "")).join("；") : texts[0];
}

function codeText(warning: string): string {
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
  return Object.hasOwn(labels, key) ? labels[key] : key;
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
    const key = typeof row.pending_key === "string" ? row.pending_key : "";
    const which = key ? `待记项 ${key} ` : typeof row.index === "number" ? `第 ${row.index + 1} 条` : "一条";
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
    const transcribed = Number(row.transcribed_image_count ?? 0) || 0;
    lines.push([
      String(row.original_name || row.title || row.stored_name || row.inbox_entry_id || "").trim(),
      error ? `${status || "入库失败"}：${error}` : status,
      Number(row.section_count) > 0 ? `${String(row.section_count)} 节` : "",
      Number(row.table_count) > 0 ? `${String(row.table_count)} 个表格` : "",
      images > 0 && transcribed > 0 ? `${images} 张图片（${transcribed} 张有转写，${IMAGE_TRANSCRIPT_LABEL}）`
        : images > 0 ? `${images} 张图片未转写` : "",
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
      labelOf(PROPERTY_LABELS, row.property),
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
  "extract.foundation_extractor": "基础、楼梯与后浇带",
  "extract.index_bubble": "索引符号",
  "extract.index_crossref": "索引对照",
  "extract.legend": "图例",
  "extract.level_elevation": "标高",
  "extract.line_bucket_extractor": "线型分组",
  "extract.opening_sill_height": "洞口窗台高",
  "extract.opening_symbol_extractor": "洞口符号",
  "extract.parser_pack_ground": "解析包入库",
  "extract.pingfa_beam_mark": "平法梁标注",
  "extract.project_skeleton": "整套图标高体系",
  "extract.region_extractor": "图框区域",
  "extract.section_index_reconcile": "剖切索引对图",
  "extract.sheet_census": "图纸目录",
  "extract.slab_extractor": "板",
  "extract.storey_elevation_system": "层高对照",
  "extract.storey_height": "层高",
  "extract.structure_schedule_row_extractor": "结构表格行",
  "extract.structure_specialist_ground": "结构专项候选",
  "extract.structure_wall_band_extractor": "剪力墙",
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
  "plan.consistency_scan": "方案一致性扫描",
  "review.plan_overview_check": "工程概况核对",
  "plan.annotate_review": "生成批注版",
  "plan.intake": "方案入库",
  "review.full_plan_against_drawings": "全方案对图审查",
  "review.drawing_evidence_for_plan": "方案相关图纸证据",
  "review.member_against_plan": "构件参数对方案",
  "review.requirements_against_plan": "图纸要求对方案",
  "review.findings.record": "记录审查问题",
  "review.findings.list": "审查问题列表",
  "review.findings.pending": "待记问题清单",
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
  "assist.resolve": "模型辅助判读",
  "plan.read_images": "方案图片转写",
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
  if (capabilityId === ASSIST_RESOLVE_ID) {
    const refs = listLength(args.fact_refs);
    return joined(
      refs ? `${refs} 个候选` : assistTaskLabel(args.task) || "辅助任务",
      args.drawing_id && `图纸 ${String(args.drawing_id)}`,
    );
  }
  if (capabilityId === PLAN_READ_IMAGES_ID) {
    const images = listLength(args.image_ids);
    return images ? `${images} 张图片` : "";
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

const ASSIST_RESOLVE_ID = "assist.resolve";

const ASSIST_TASK_LABELS: Readonly<Record<string, string>> = {
  "structure.level_alias": "标高名称归并",
  "structure.slab_note_clause": "板说明条款拆解",
};

/** Reasons said in their own sentence; any other reads as its status (ASSIST_STATUS_TEXTS). */
const ASSIST_REASON_TEXTS: Readonly<Record<string, string>> = {
  project_budget: "这版图纸的模型辅助额度已用完，图纸重新入库后恢复",
  session_quota: "本次对话的模型辅助额度已用完",
  drawings_changed: "图纸已重新入库，按旧图纸进行的判读已停止",
  answered_before: "之前已判读过，没有可采纳的提案",
  nothing_to_ask: "没有需要模型判读的内容",
  no_drawings: "还没有可读的图纸数据",
  store_failed: "提案已核对，但没能存入工作区",
  budget_too_small_for_level: "这项判读放不进一次工具调用，本次没有运行",
  assist_not_wired: "本项目没有接入模型辅助，本次没有调用模型",
};

const ASSIST_STATUS_TEXTS: Readonly<Record<string, string>> = {
  disabled: "模型辅助未开启，本次没有调用模型",
  unavailable: "模型服务暂不可用，本次没有判读结果",
  budget_exhausted: "模型辅助额度已用完",
  timeout: "模型判读超时或被中断",
  invalid_output: "模型的回答没通过代码核对，已丢弃",
  error: "辅助任务出错，本次没有判读结果",
  completed: "模型没有给出能通过核对的结论",
  partial: "模型没有给出能通过核对的结论",
};

const ASSIST_CHIP_LABELS: Readonly<Record<string, string>> = {
  running: "判读中",
  partial: "部分完成",
  disabled: "未开启",
  unavailable: "不可用",
  budget_exhausted: "额度用完",
  timeout: "超时",
  invalid_output: "已丢弃",
};

const ASSIST_COUNT_LABELS: ReadonlyArray<readonly [key: string, label: string]> = [
  ["accepted", "采纳"],
  ["abstained", "弃权"],
  ["dropped", "未通过核对"],
  ["unverifiable", "原文无法核对"],
  ["not_attempted", "未作答"],
];

const ASSIST_SUBJECT_LABELS: Readonly<Record<string, string>> = {
  proposed: "已给提案",
  running: "判读中",
  abstained: "模型弃权",
  dropped: "未通过核对",
  unverifiable: "原文无法核对",
  no_proposal: "无可采纳提案",
  not_found: "不在图纸事实中",
  no_assist_task: "没有对应的辅助任务",
};

const ASSIST_FLAG_LABELS: Readonly<Record<string, string>> = {
  architectural_elevation: "建筑标高",
  implausible_thickness: "板厚超出常见范围",
  scope_unlocated: "范围未在本图标出",
};

const ASSIST_SCOPE_LABELS: Readonly<Record<string, string>> = {
  default: "默认",
};

/** Said in the card's own lines, so not repeated from the warnings (running, drawings left, truncated). */
const ASSIST_COVERED_WARNING = /^(模型判读(正在|仍在)后台进行（|还有 \d+ 张图本次未处理：|本次 \d+ 条提案只返回前 \d+ 条)/;

function assistTaskLabel(value: unknown): string {
  const tasks = Array.isArray(value) ? value : [value];
  return [...new Set(tasks.map((task) => ownLabel(ASSIST_TASK_LABELS, task)).filter(Boolean))].join("、");
}

/** Never a countdown once the result stops asking for the same call: the extractors read it then. */
function assistRunningText(assist: Record<string, unknown>): string {
  const job = asRecord(assist.job);
  const jobs = Number(job.jobs ?? 1);
  const elsewhere = job.reason === "running_elsewhere" ? jobs : Number(job.running_elsewhere ?? 0);
  const done = Number(job.done ?? 0);
  const total = Number(job.total ?? 0);
  const progress = total > 0 ? `（模型请求 ${done}/${total}）` : "";
  const state = jobs > 1
    ? `${jobs} 个判读任务在后台进行${progress}${elsewhere ? `，其中 ${elsewhere} 个另一进程正在判读` : ""}`
    : elsewhere ? "另一进程正在判读" : `后台判读中${progress}`;
  const poll = assist.poll_after_s;
  return joined(
    state,
    typeof poll === "number" && poll > 0 ? `约 ${poll} 秒后可再取` : "结果会出现在下一次提取器调用里",
  );
}

function assistOutcomeText(assist: Record<string, unknown>): string {
  return ownLabel(ASSIST_REASON_TEXTS, assist.reason)
    || ownLabel(ASSIST_STATUS_TEXTS, assist.status)
    || ASSIST_STATUS_TEXTS.completed;
}

function assistCountsText(assist: Record<string, unknown>): string {
  const counts = asRecord(assist.counts);
  const parts = ASSIST_COUNT_LABELS
    .filter(([key]) => Number(counts[key] ?? 0) > 0)
    .map(([key, label]) => `${label} ${Number(counts[key])}`);
  if (!parts.length) return "";
  const requested = Number(counts.requested ?? 0);
  return joined(requested > 0 ? `判读 ${requested} 项` : "", ...parts);
}

function assistSubjectsText(data: Record<string, unknown>): string {
  const subjects = asObjectList(data, ["subjects"]);
  if (!subjects.length) return "";
  const tally = new Map<string, number>();
  for (const row of subjects) {
    const label = ownLabel(ASSIST_SUBJECT_LABELS, row.state) || "其他";
    tally.set(label, (tally.get(label) ?? 0) + 1);
  }
  return `候选 ${subjects.length} 个：${[...tally].map(([label, count]) => `${label} ${count}`).join(" · ")}`;
}

/** A binding scope written as bare axis labels, such as 9-10 or 1-2/A-G. */
const AXIS_LABELS_ONLY = /^[A-Za-z0-9]+(?:[-–~～][A-Za-z0-9]+)?(?:\/[A-Za-z0-9]+(?:[-–~～][A-Za-z0-9]+)?)*$/;

function levelAliasGist(answer: Record<string, unknown>): string {
  const named = `${String(answer.mark ?? "").trim()}${answer.name ? `「${String(answer.name).trim()}」` : ""}`;
  const value = present(answer.value_text) ? String(answer.value_text) : levelText(answer.value_m);
  const candidates = textList(answer.value_texts).length ? textList(answer.value_texts) : textList(
    (Array.isArray(answer.values_m) ? answer.values_m : []).map(levelText),
  );
  const range = answer.axis_from && answer.axis_to ? `${String(answer.axis_from)}–${String(answer.axis_to)} 轴` : "";
  const scope = String(answer.binding_scope ?? "").trim();
  return joined(
    named,
    value ? `标高 ${value}` : candidates.length ? `未取定，候选 ${candidates.join("、")}` : "",
    scope ? `范围 ${scope}${AXIS_LABELS_ONLY.test(scope) ? " 轴" : ""}` : range && `范围 ${range}`,
    present(answer.note) && clip(String(answer.note).trim()),
  );
}

function slabClauseGist(answer: Record<string, unknown>): string {
  const labels = textList(asRecord(answer.axis_range).labels);
  const scope = labels.length === 2
    ? `${labels[0]}–${labels[1]} 轴`
    : textList(answer.scope_texts).join("、") || ownLabel(ASSIST_SCOPE_LABELS, answer.scope_kind);
  const value = String(answer.value_text ?? "").trim();
  return joined(
    `${ownLabel(SLAB_QUANTITY_LABELS, answer.quantity) || "数值"}${value ? ` ${value}` : ""}`,
    scope && `范围 ${scope}`,
    answer.applies === false && "未套用",
    present(answer.clause_text) && `「${clip(cadText(answer.clause_text))}」`,
  );
}

/** One proposal as its drawing and gist; never its ref, subject or evidence handles. */
function assistProposalLine(row: Record<string, unknown>): string {
  const answer = asRecord(row.answer);
  const gist = row.task === "structure.level_alias"
    ? levelAliasGist(answer)
    : row.task === "structure.slab_note_clause"
      ? slabClauseGist(answer)
      : quoted(asObjectList(row, ["evidence"]).map((item) => clip(cadText(item.text))).filter(Boolean).slice(0, 1));
  const flags = textList(row.flags).map((flag) => ownLabel(ASSIST_FLAG_LABELS, flag)).filter(Boolean);
  return joined(String(answer.formal_number ?? "").trim() || sheetOf(row), gist || "1 条提案", ...flags);
}

/** The assist.resolve card: its state, then the proposals' gists. No status word, task id or ref in English. */
function formatAssistLines(data: Record<string, unknown> | null | undefined): string[] {
  if (!data) return [];
  const assist = asRecord(data.assist);
  const proposals = asObjectList(data, ["proposals"]);
  const label = assistTaskLabel(assist.task ?? asObjectList(data, ["runs"]).map((row) => row.task));
  const running = assist.status === "running";
  const head = running
    ? assistRunningText(assist)
    : proposals.length
      ? `${proposals.length} 条提案已逐字核对（不是图纸事实）`
      : assistOutcomeText(assist);
  const lines = [joined(label, head)];
  if (running && proposals.length) lines.push(`已核对的提案 ${proposals.length} 条（不是图纸事实）`);
  const tally = assistCountsText(assist) || assistSubjectsText(data);
  if (tally) lines.push(tally);
  const calls = Number(assist.model_calls ?? 0);
  if (calls > 0) lines.push(`本次请求模型 ${calls} 次`);
  else if (proposals.length) lines.push("读取已存结果，未再请求模型");
  lines.push(...proposals.map(assistProposalLine));
  const pending = Number(asRecord(data.pending).count ?? 0);
  if (pending > 0) lines.push(`还有 ${pending} 张图待处理`);
  return lines;
}

const TRUNCATED_COUNTS = /^(\d+)\/(\d+) · /;

function formatAssistOut(parsed: ParsedEnvelope): string {
  const lines: string[] = [];
  if (parsed.errorCode) lines.push(errorCodeLabel(parsed.errorCode));
  if (parsed.recoveryHint) lines.push(parsed.recoveryHint);
  lines.push(...formatAssistLines(parsed.data));
  const truncated = TRUNCATED_COUNTS.exec(parsed.countsLine);
  if (truncated) lines.push(`共 ${truncated[2]} 条提案，只列出前 ${truncated[1]} 条，其余已存入工作区`);
  lines.push(...parsed.warnings.filter((warning) => !ASSIST_COVERED_WARNING.test(warning)).map(warningText));
  return lines.join("\n");
}

const PLAN_READ_IMAGES_ID = "plan.read_images";
const IMAGE_ROWS_SHOWN = 8;
const IMAGE_LINE_MAX = 80;

const IMAGE_KIND_LABELS: Readonly<Record<string, string>> = {
  table: "表格",
  drawing: "示意图",
  photo: "照片",
  logo: "标志",
  other: "其他图片",
};

/** Why a picture has no transcript, by its transcript_status. */
const IMAGE_STATUS_TEXTS: Readonly<Record<string, string>> = {
  not_run: "尚未转写",
  running: "正在后台转写",
  disabled: "图片转写未开启",
  unavailable: "暂不能转写",
  omitted: "转写因篇幅未列出",
  skipped_decorative: "装饰性图片，不转写",
  unsupported_format: "格式不支持，不转写",
};

const READ_IMAGES_CHIP_LABELS: Readonly<Record<string, string>> = {
  running: "转写中",
  partial: "部分完成",
  disabled: "未开启",
  unavailable: "不可用",
  budget_exhausted: "额度用完",
};

/** Said in the card's own lines, so not repeated from the warnings. */
const READ_IMAGES_COVERED_WARNING = /^图片转写(正在|仍在)后台进行（/;

function imagePlace(image: Record<string, unknown>): string {
  const section = String(image.section ?? image.section_path ?? "").trim();
  const ordinal = String(image.ordinal ?? "").trim();
  return joined(section || "方案开头", ordinal && `图 ${ordinal}`);
}

const UNCERTAIN_MARK = "※";

/**
 * A transcript's first rows (cells joined by " | ") and lines, clipped. Cells and lines in `uncertain` (unclear,
 * or read otherwise the second time) carry ※, said once above; a transcript whose two reads mostly differed is
 * said to be unclear as a whole instead.
 */
function transcriptLines(transcript: Record<string, unknown>): string[] {
  const uncertain = new Set(textList(transcript.uncertain));
  const whole = asRecord(transcript.read_check).all_uncertain === true;
  let marks = 0;
  const marked = (text: string, place: string): string => {
    if (whole || !uncertain.has(place)) return text;
    marks += 1;
    return `${UNCERTAIN_MARK}${text}`;
  };
  const rows = (Array.isArray(transcript.rows) ? transcript.rows : [])
    .map((row, r) => (Array.isArray(row) ? row.map((cell, c) => marked(String(cell ?? "").trim(), `r${r + 1}c${c + 1}`)) : []))
    .filter((cells) => cells.some(Boolean))
    .map((cells) => cells.join(" | "));
  const texts = (Array.isArray(transcript.free_text) ? transcript.free_text : [])
    .map((line, t) => [String(line ?? "").trim(), `t${t + 1}`] as const)
    .filter(([text]) => text)
    .map(([text, place]) => marked(text, place));
  const lines = [...rows, ...texts];
  const shown = lines.slice(0, IMAGE_ROWS_SHOWN).map((line) => detailLine(clip(line, IMAGE_LINE_MAX)));
  if (lines.length > IMAGE_ROWS_SHOWN) shown.push(detailLine(`…共 ${lines.length} 行`));
  const doubt = whole
    ? "两遍读图出入大，整张按看不清对待，需人工核对"
    : marks ? `${UNCERTAIN_MARK} 为看不清或两遍读得不一样的格或条（${marks} 处），需人工核对` : "";
  return doubt ? [detailLine(doubt), ...shown] : shown;
}

const FIGURE_KIND_LABELS: Readonly<Record<string, string>> = {
  shapes: "Word 图形",
  chart: "Word 图表",
  diagram: "SmartArt 图形",
};

/** A plan.read page's Word figures: where each sits, then its text-box text (plan text; the drawing is not read). */
function formatPlanFigureLines(figures: Record<string, unknown>[]): string[] {
  const lines: string[] = [];
  for (const figure of figures) {
    const texts = textList(figure.texts);
    lines.push(joined(
      String(figure.section ?? figure.section_path ?? "").trim() || "方案开头",
      ownLabel(FIGURE_KIND_LABELS, figure.figure_kind) || "Word 图形",
      texts.length ? `${FIGURE_TEXT_LABEL}，图形未读` : "文字和图形未读",
    ));
    lines.push(...texts.slice(0, IMAGE_ROWS_SHOWN).map((text) => detailLine(clip(text, IMAGE_LINE_MAX))));
    if (texts.length > IMAGE_ROWS_SHOWN) lines.push(detailLine(`…共 ${texts.length} 条`));
  }
  return lines;
}

/** Image blocks: where each picture sits, then its transcript (always labelled 图片转写·待核对) or why there is none. */
function formatPlanImageLines(
  images: Record<string, unknown>[],
  options: { transcribedOnly?: boolean } = {},
): string[] {
  const lines: string[] = [];
  for (const image of images) {
    const transcript = asRecord(image.transcript);
    if (Object.keys(transcript).length) {
      lines.push(joined(
        imagePlace(image),
        ownLabel(IMAGE_KIND_LABELS, transcript.image_kind),
        IMAGE_TRANSCRIPT_LABEL,
        transcript.illegible === true && "部分看不清",
      ));
      lines.push(...transcriptLines(transcript));
    } else if (!options.transcribedOnly) {
      lines.push(joined(imagePlace(image), ownLabel(IMAGE_STATUS_TEXTS, image.transcript_status) || "未转写"));
    }
  }
  return lines;
}

/** The plan.read_images card under its backend summary: each picture's place and transcript, labelled. */
function formatReadImagesOut(parsed: ParsedEnvelope): string {
  const lines: string[] = [];
  if (parsed.errorCode) lines.push(errorCodeLabel(parsed.errorCode));
  if (parsed.recoveryHint) lines.push(parsed.recoveryHint);
  lines.push(...formatPlanImageLines(asObjectList(parsed.data, ["images"])));
  const calls = Number(asRecord(parsed.data?.assist).model_calls ?? 0);
  if (calls > 0) lines.push(`本次请求模型 ${calls} 次`);
  lines.push(...parsed.warnings.filter((warning) => !READ_IMAGES_COVERED_WARNING.test(warning)).map(warningText));
  return lines.join("\n");
}

export function formatEnvelopeOut(parsed: ParsedEnvelope): string {
  if (parsed.capabilityId === ASSIST_RESOLVE_ID) return formatAssistOut(parsed);
  if (parsed.capabilityId === PLAN_READ_IMAGES_ID) return formatReadImagesOut(parsed);
  const resolveLines = parsed.capabilityId === "ui.selection.resolve"
    ? formatSelectionHitLines(parsed.data)
    : [];
  const planLines = PLAN_CAPABILITIES.has(parsed.capabilityId)
    ? formatPlanHitLines(parsed.capabilityId, parsed.data)
    : [];
  const reviewLines = REVIEW_CAPABILITIES.has(parsed.capabilityId)
    ? formatReviewLines(parsed.capabilityId, parsed.data, parsed.warnings)
    : [];
  const extractLines = formatExtractLines(parsed.capabilityId, parsed.data);
  const body = [...resolveLines, ...planLines, ...reviewLines, ...extractLines].join("\n");
  const lines: string[] = [];
  if (parsed.errorCode) lines.push(errorCodeLabel(parsed.errorCode));
  if (parsed.recoveryHint) lines.push(parsed.recoveryHint);
  // An ok envelope carries its caveat here, not in error.recovery_hint. Without
  // this the resolve branch below prints hits and nothing says they are stand-ins.
  // A warning the body already says in words (reveal's undelivered reason) is not repeated.
  const assistRunning = Object.hasOwn(EXTRACT_LINES, parsed.capabilityId)
    && asRecord(parsed.data?.assist).status === "running";
  lines.push(...parsed.warnings
    .filter((warning) => !(assistRunning && EXTRACT_COVERED_WARNING.test(warning)))
    .map(warningText)
    .filter((text) => !body.includes(text)));
  if (parsed.countsLine) lines.push(parsed.countsLine);
  if (assistRunning) lines.push(EXTRACT_ASSIST_RUNNING);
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
  else if (extractLines.length) lines.push(...extractLines);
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
  // Its backend summary names the task by id.
  if (parsed.capabilityId === ASSIST_RESOLVE_ID) {
    return formatAssistLines(parsed.data)[0]
      || joined(parsed.errorCode && errorCodeLabel(parsed.errorCode), parsed.recoveryHint)
      || fallback;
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
  // A job still running comes back as an empty envelope; "无结果" would say it found nothing.
  if (parsed?.capabilityId === ASSIST_RESOLVE_ID && parsed.status !== "error") {
    const chip = ownLabel(ASSIST_CHIP_LABELS, asRecord(parsed.data?.assist).status);
    if (chip) return chip;
  }
  if (parsed?.capabilityId === PLAN_READ_IMAGES_ID && parsed.status !== "error") {
    const chip = ownLabel(READ_IMAGES_CHIP_LABELS, asRecord(parsed.data?.assist).status);
    if (chip) return chip;
  }
  if (key === "truncated") return truncatedLabel(parsed?.nextPage === true);
  return STATUS_CHIP_LABELS[key] ?? status;
}
