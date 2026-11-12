import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  canonicalCapabilityId,
  emptyCopyFor,
  errorCodeLabel,
  formatEnvelopeOut,
  formatExtractLines,
  formatPlanHitLines,
  formatReviewLines,
  formatSelectionHitLines,
  parseToolEnvelope,
  resolveCardSummary,
  resolveToolCardState,
  sheetNumbersFromEnvelope,
  statusChipLabel,
  summarizeToolArgs,
  toolTitle,
  toolWireName,
  warningText,
  NOT_IN_PLAN_TEXT_EMPTY_COPY,
  PAGE_PAST_END_COPY,
  PLAN_CHECK_NOT_OPENED_COPY,
  PLAN_EMPTY_COPY,
  PLAN_IMAGES_UNCHECKED_COPY,
  PLAN_NO_PARAMS_COPY,
  PLAN_NOT_RECONCILED_COPY,
  PLAN_TEXT_UNSEARCHED_COPY,
  REVIEW_EMPTY_COPY,
} from "./envelopeView.ts";

const groundLines = formatSelectionHitLines({
  hits: [{
    object_revision_ref: "",
    source: "ground_fact",
    mapped_type: "axis",
    preview: {
      object_type: "axis",
      fact_kind: "axis_source",
      label: "3",
      family: "numeric",
      fact_ref: "ground.axis-source:abc@1",
      bbox: [-132362.78, -12374.31, -132362.78, 1575.95],
      position_key: "3@B03",
    },
  }],
});
assert.equal(groundLines.length, 1);
assert.match(groundLines[0], /Ground axis/);
assert.match(groundLines[0], /label=3/);
assert.match(groundLines[0], /无参数卡/);
assert.match(groundLines[0], /bbox=/);
assert.match(groundLines[0], /position_key=3@B03/);

const emptyPreview = formatSelectionHitLines({
  hits: [{
    object_revision_ref: "",
    source: "ground_fact",
    mapped_type: "axis",
    preview: {},
  }],
});
assert.equal(emptyPreview[0], "Ground axis 命中，但 preview 为空，无法展示轴号/参数");

const parsed = parseToolEnvelope(JSON.stringify({
  status: "ok",
  summary: "选中解析到 1 个编译器预览对象，尚未入账。",
  capability_id: "ui.selection.resolve",
  data: {
    hits: [{
      object_revision_ref: "",
      source: "ground_fact",
      mapped_type: "axis",
      preview: { object_type: "axis", fact_kind: "axis_source", label: "3" },
    }],
  },
  counts: { returned: 1, total: 1 },
}));
assert.ok(parsed);
assert.match(parsed.summary, /编译器预览/);
const out = formatEnvelopeOut(parsed);
assert.match(out, /label=3/);
assert.doesNotMatch(out, /编译器预览/);
const cardTitle = resolveCardSummary(parsed, "fallback");
assert.match(cardTitle, /label=3/);
assert.doesNotMatch(cardTitle, /编译器预览/);

const searchLines = formatPlanHitLines("plan.search", {
  hits: [{
    fact_ref: "ground.plan-param:secret@1",
    member_id_norm: "KL1",
    param_type: "section_mm",
    quote: "截面 300×700",
    section_path: "2.1",
  }],
});
assert.equal(searchLines.length, 1);
assert.match(searchLines[0], /^KL1 截面/);
assert.doesNotMatch(searchLines[0], /section_mm/);
assert.match(searchLines[0], /2\.1/);
assert.match(searchLines[0], /截面 300×700/);
assert.doesNotMatch(searchLines[0], /fact_ref/);
assert.doesNotMatch(searchLines[0], /ground\.plan-param/);

const emptyQuote = formatPlanHitLines("plan.search", {
  hits: [{ member_id_norm: "KL9", param_type: "section_mm", quote: "", section_path: "9.9" }],
});
assert.equal(emptyQuote[0], "KL9 截面：方案未写该内容");
assert.equal(
  formatPlanHitLines("plan.search", { hits: [{ member_id_norm: "KL9", param_type: "pour_sequence", quote: "" }] })[0],
  "KL9 pour_sequence：方案未写该内容",
  "an unknown param type stays as it is",
);

const emptySearch = parseToolEnvelope(JSON.stringify({
  status: "empty",
  summary: "施工方案侧：没有命中。",
  capability_id: "plan.search",
  data: { hits: [], items: [] },
  counts: { returned: 0, total: 0 },
}));
assert.ok(emptySearch);
const emptyOut = formatEnvelopeOut(emptySearch);
assert.equal(emptyOut.split("\n").at(-1), PLAN_EMPTY_COPY);
assert.doesNotMatch(emptyOut, /施工方案侧：没有命中/);
assert.equal(resolveCardSummary(emptySearch, "fallback"), PLAN_EMPTY_COPY);

const searchParsed = parseToolEnvelope(JSON.stringify({
  status: "ok",
  summary: "施工方案侧：1 条参数，不得当图纸事实引用。",
  capability_id: "plan.search",
  data: {
    hits: [{
      fact_ref: "ground.plan-param:kl1@1",
      member_id_norm: "KL1",
      param_type: "section_mm",
      quote: "截面 300×700",
      section_path: "2.1",
    }],
  },
  counts: { returned: 1, total: 1 },
}));
assert.ok(searchParsed);
const searchOut = formatEnvelopeOut(searchParsed);
assert.match(searchOut, /2\.1 「截面 300×700」/);
assert.doesNotMatch(searchOut, /不得当图纸事实/);
assert.doesNotMatch(searchOut, /fact_ref/);
assert.match(resolveCardSummary(searchParsed, "fallback"), /KL1 截面/);

const checkLines = formatPlanHitLines("plan.cross_check", {
  findings: [{
    finding_id: "abc",
    status: "deviation",
    member_id_norm: "KL1",
    param_type: "concrete_grade",
    plan_value: { raw: "C30", norm: "C30" },
    plan_ref: { fact_ref: "ground.plan-param:hide@1", section_path: "2.1", quote: "混凝土强度等级 C30" },
  }],
});
assert.match(checkLines[0], /^KL1 强度 · 偏差 · 方案 C30/);
assert.doesNotMatch(checkLines[0], /concrete_grade|deviation/);
assert.match(checkLines[0], /2\.1 「混凝土强度等级 C30」/);
assert.doesNotMatch(checkLines[0], /fact_ref/);
assert.doesNotMatch(checkLines[0], /ground\.plan-param/);

const prefixedEmptyRaw = [
  "施工方案侧：没有命中。",
  "换构件号或更短的词再搜",
  JSON.stringify({
    ok: true,
    status: "empty",
    capability_id: "plan.search",
    summary: "施工方案侧：没有命中。",
    data: { hits: [], items: [] },
    counts: { returned: 0, total: 0 },
  }, null, 2),
].join("\n");
assert.equal(resolveToolCardState(prefixedEmptyRaw, false), "empty");
const prefixedEmpty = parseToolEnvelope(prefixedEmptyRaw);
assert.ok(prefixedEmpty);
assert.equal(prefixedEmpty.status, "empty");
assert.equal(resolveCardSummary(prefixedEmpty, "fallback"), PLAN_EMPTY_COPY);
assert.match(formatEnvelopeOut(prefixedEmpty), new RegExp(PLAN_EMPTY_COPY));
assert.doesNotMatch(formatEnvelopeOut(prefixedEmpty), /\{/);

// Body hits (match=body) carry no member or parameter: the line is section path and quote only.
const bodyLines = formatPlanHitLines("plan.search", {
  hits: [
    {
      match: "body", section_path: "3.1", section: "3.1混凝土质量要求",
      quote: "基础筏板属大体积混凝土,需添加粉煤灰", paragraph_id: "p7", inbox_entry_id: "inbox:reference:a",
    },
    {
      match: "body", section_path: "1.3", section: "1.3工程概况",
      quote: "1)混凝土结构各部位砼强度等级详见下表:", paragraph_id: "p2", inbox_entry_id: "inbox:reference:a",
      images_after: true,
    },
  ],
});
assert.deepEqual(bodyLines, [
  "3.1 「基础筏板属大体积混凝土,需添加粉煤灰」",
  "1.3 「1)混凝土结构各部位砼强度等级详见下表:」（后接未转写图片）",
]);

// An empty plan.search says "未写" only when reading_coverage shows the whole text was searched.
function emptyPlanSearch(coverage) {
  return parseToolEnvelope(JSON.stringify({
    status: "empty",
    summary: "施工方案侧：查过参数和正文，方案中没有「P8」。",
    capability_id: "plan.search",
    data: { hits: [], items: [], match_counts: { param: 0, body: 0 }, reading_coverage: coverage },
    counts: { returned: 0, total: 0 },
  }));
}
for (const [coverage, copy] of [
  [{ body_text: "searched", documents: 1, paragraphs: 120 }, PLAN_EMPTY_COPY],
  [{ body_text: "searched", documents: 1, paragraphs: 120, embedded_media_count: 7, embedded_images: "not_transcribed" },
    PLAN_IMAGES_UNCHECKED_COPY],
  [{ body_text: "partial", documents: 1, paragraphs: 80, incomplete_entries: ["inbox:reference:a"] }, PLAN_TEXT_UNSEARCHED_COPY],
  [{ body_text: "not_searched", unsearched_entries: ["inbox:reference:a"], unsearched_count: 1 }, PLAN_TEXT_UNSEARCHED_COPY],
]) {
  const parsed = emptyPlanSearch(coverage);
  assert.ok(parsed);
  assert.equal(resolveCardSummary(parsed, "fallback"), copy, coverage.body_text);
  assert.equal(formatEnvelopeOut(parsed).split("\n").at(-1), copy, coverage.body_text);
}
assert.equal(PLAN_IMAGES_UNCHECKED_COPY, "方案文字未写，图片内容未核对");

// An empty drawing-evidence or full-review page, plan list or section tree is not "the plan does not say it",
// and neither is a page past the end of what the filters left.
function emptyEnvelope(capabilityId, data) {
  return parseToolEnvelope(JSON.stringify({
    status: "empty", capability_id: capabilityId, summary: "没有内容。", data, counts: { returned: 0, total: 0 },
  }));
}
for (const [capabilityId, data, copy] of [
  ["review.drawing_evidence_for_plan", {
    drawing_evidence: [], source_counts: { drawing_candidates_total: 718, drawing_candidates_filtered: 0 },
    page: { offset: 0, limit: 20, returned: 0, next_offset: null },
  }, "按所给条件没有找到图纸证据"],
  ["review.drawing_evidence_for_plan", {
    drawing_evidence: [], source_counts: { drawing_candidates_total: 718, drawing_candidates_filtered: 53 },
    page: { offset: 60, limit: 20, returned: 0, next_offset: null },
  }, PAGE_PAST_END_COPY],
  ["review.full_plan_against_drawings", {
    findings: [], summary_counts: { total: 0 }, page: { offset: 0, limit: 20, returned: 0, next_offset: null },
  }, "按所给条件没有比对结果"],
  ["review.full_plan_against_drawings", {
    findings: [], summary_counts: { total: 41 }, page: { offset: 60, limit: 20, returned: 0, next_offset: null },
  }, PAGE_PAST_END_COPY],
  ["plan.read", { chunks: [], page: { offset: 700, limit: 50, returned: 0, next_offset: null, total: 591 } },
    PAGE_PAST_END_COPY],
  ["plan.read", { chunks: [], page: { offset: 0, limit: 50, returned: 0, next_offset: null, total: 0 } },
    PLAN_EMPTY_COPY],
  ["plan.list", { documents: [], items: [], counts: { documents: 0, params: 0 } }, "尚未上传施工方案"],
  ["plan.sections", { sections: [], items: [] }, "方案没有可识别的章节"],
]) {
  const parsed = emptyEnvelope(capabilityId, data);
  assert.ok(parsed);
  assert.equal(resolveCardSummary(parsed, emptyCopyFor(capabilityId)), copy, capabilityId);
  assert.equal(formatEnvelopeOut(parsed).split("\n").at(-1), copy, capabilityId);
}
assert.equal(
  emptyCopyFor("review_drawing_evidence_for_plan"),
  NOT_IN_PLAN_TEXT_EMPTY_COPY["review.drawing_evidence_for_plan"],
);
assert.equal(emptyCopyFor("plan_cross_check"), PLAN_NOT_RECONCILED_COPY);
assert.equal(emptyCopyFor("ui_show_plan_check"), PLAN_NOT_RECONCILED_COPY);

function groundHit(label, role) {
  const hit = {
    object_revision_ref: "",
    source: "ground_fact",
    mapped_type: "axis",
    preview: { object_type: "axis", fact_kind: "axis_source", label },
  };
  if (role) hit.role = role;
  return hit;
}

function resolveEnvelope(hits, warnings) {
  const row = {
    ok: true,
    status: "ok",
    capability_id: "ui.selection.resolve",
    summary: "选中解析完成。",
    data: { hits },
    counts: { returned: hits.length, total: hits.length },
  };
  if (warnings) row.warnings = warnings;
  return parseToolEnvelope(JSON.stringify(row));
}

// The card title follows role, not array order: hits[0] here is a neighbour.
const rolePrimary = resolveEnvelope([groundHit("9", "related"), groundHit("3", "primary")]);
assert.ok(rolePrimary);
assert.match(resolveCardSummary(rolePrimary, "fallback"), /label=3/);
assert.doesNotMatch(resolveCardSummary(rolePrimary, "fallback"), /label=9/);

// Handle matched nothing, so every hit is related. The title must report the
// miss rather than promote a neighbour, and must not quote its parameters.
const allRelated = resolveEnvelope([groundHit("9", "related"), groundHit("10", "related")]);
assert.ok(allRelated);
const relatedTitle = resolveCardSummary(allRelated, "fallback");
assert.equal(relatedTitle, "未命中所指对象・2 个邻近命中");
assert.doesNotMatch(relatedTitle, /label=/);

// A hit that carries no role at all is not a primary candidate once any other
// hit does carry one; without this it would silently win the title back.
const mixedRole = resolveEnvelope([groundHit("9"), groundHit("10", "related")]);
assert.ok(mixedRole);
assert.equal(resolveCardSummary(mixedRole, "fallback"), "未命中所指对象・2 个邻近命中");

// Envelopes from before roles existed keep the old first-hit behaviour.
const noRole = resolveEnvelope([groundHit("9"), groundHit("10")]);
assert.ok(noRole);
assert.match(resolveCardSummary(noRole, "fallback"), /label=9/);

// The caveat lives at the envelope top level, not under data, and the resolve
// branch used to drop it: the user saw stand-in hits with nothing saying so.
const warned = resolveEnvelope(
  [groundHit("9", "related")],
  ["hint=handle_absent_from_sheet 所问句柄不在本图。"],
);
assert.ok(warned);
assert.deepEqual(warned.warnings, ["hint=handle_absent_from_sheet 所问句柄不在本图。"]);
assert.match(formatEnvelopeOut(warned), /所问句柄不在本图/);
assert.deepEqual(resolveEnvelope([groundHit("3", "primary")]).warnings, []);

// DSH hands the card wire names and rewrites capability_id in the envelope text
// the same way; formatting still keys on the dotted id.
assert.equal(toolWireName("review.findings.record"), "review_findings_record");
assert.equal(canonicalCapabilityId("review_findings_record"), "review.findings.record");
assert.equal(canonicalCapabilityId("plan_search"), "plan.search");
assert.equal(canonicalCapabilityId("ui_selection_resolve"), "ui.selection.resolve");
assert.equal(canonicalCapabilityId("plan.read"), "plan.read");
assert.equal(canonicalCapabilityId("bash"), "bash");
assert.equal(toolTitle("ui_reveal_findings"), "图上标出问题");
assert.equal(toolTitle("ui.catalog.documents"), "已上传资料");
assert.equal(toolTitle("plan_annotate_review"), "生成批注版");
assert.equal(toolTitle("plan_list"), "方案清单");
assert.equal(toolTitle("plan.sections"), "方案目录");
assert.equal(toolTitle("plan_search"), "方案检索");
assert.equal(toolTitle("plan_cross_check"), "方案参数核对");
assert.equal(toolTitle("ui_catalog_sheets"), "图纸清单");
assert.equal(toolTitle("ui_catalog_regions"), "图纸区域");
assert.equal(toolTitle("ui_show_sheet"), "打开图纸");
assert.equal(toolTitle("ui__show_sheet"), "打开图纸", "legacy double-underscore wire name");
assert.equal(toolTitle("ui_show_scene"), "打开三维");
assert.equal(toolTitle("ui_state_get"), "界面状态");
assert.equal(toolTitle("ui_selection_resolve"), "解析选中图元");
assert.equal(toolTitle("ui_reset_view"), "复位视图");
assert.equal(toolTitle("ground_query"), "图纸事实查询");
assert.equal(toolTitle("ground_search_text"), "图纸文字检索");
assert.equal(toolTitle("ground.expand"), "展开图纸事实");
assert.equal(toolTitle("extract_axis_grid"), "图纸提取：轴网");
assert.equal(toolTitle("view_object_card"), "视图：构件卡片");
assert.equal(toolTitle("run_code"), "运行代码");
assert.equal(toolTitle("extract_future_thing"), "图纸提取", "unknown extractor: family title");
assert.equal(toolTitle("view.future.thing"), "视图");
assert.equal(toolTitle("some_new_tool"), "工具调用", "unknown tool: generic title, never the raw id");
assert.equal(toolTitle("constructor"), "工具调用");
assert.equal(canonicalCapabilityId("ui__show_sheet"), "ui.show_sheet");

// Every registered capability has its own Chinese title under both id forms.
const dump = JSON.parse(readFileSync(new URL("../../../dsh/fixtures/capabilities.dump.json", import.meta.url), "utf8"));
const capabilityIds = dump.result.map((row) => row.capability_id);
assert.ok(capabilityIds.length >= 80, `capability dump rows: ${capabilityIds.length}`);
for (const id of capabilityIds) {
  const wire = toolWireName(id);
  const title = toolTitle(id);
  assert.match(title, /[\u4e00-\u9fff]/, `${id} has no Chinese title`);
  assert.notEqual(title, id);
  assert.notEqual(title, wire);
  assert.equal(toolTitle(wire), title, `${wire} must resolve like ${id}`);
  assert.equal(canonicalCapabilityId(wire), id, `${wire} has no explicit title`);
  if (emptyCopyFor(id) === PLAN_EMPTY_COPY) assert.match(id, /^plan\./, `${id} is not a plan tool but says 方案未写`);
}
assert.equal(emptyCopyFor("plan_search"), PLAN_EMPTY_COPY);
assert.equal(emptyCopyFor("plan_locate"), REVIEW_EMPTY_COPY["plan.locate"]);
assert.equal(emptyCopyFor("bash"), "");

function wireEnvelope(capabilityId, data, extra = {}) {
  const row = { ok: true, status: "ok", capability_id: capabilityId, summary: "完成。", data, ...extra };
  return parseToolEnvelope([row.summary, JSON.stringify(row, null, 2)].join("\n"));
}

const wireSearch = wireEnvelope("plan_search", {
  hits: [{ member_id_norm: "KL1", param_type: "section_mm", quote: "截面 300×700", section_path: "2.1" }],
});
assert.ok(wireSearch);
assert.equal(wireSearch.capabilityId, "plan.search");
assert.match(formatEnvelopeOut(wireSearch), /2\.1 「截面 300×700」/);
assert.match(resolveCardSummary(wireSearch, "fallback"), /KL1 截面/);

// A plan check that reconciled nothing says "未做对账", never "方案未写"; param_count is the plan's parameter total.
const ZERO_COUNTS = { consistent: 0, deviation: 0, missing_in_drawing: 0, missing_in_plan: 0, p0: 0, p1: 0, p2: 0, insufficient: 0 };
for (const [extra, copy] of [
  [{ param_count: 0 }, PLAN_NO_PARAMS_COPY],
  [{ param_count: 12 }, "未做对账：所给构件/参数类型没有方案参数（方案共 12 条参数）"],
  [{}, PLAN_NOT_RECONCILED_COPY],
]) {
  const parsed = wireEnvelope("plan_cross_check", { findings: [], summary_counts: ZERO_COUNTS, ...extra }, {
    status: "empty",
    summary: "施工方案侧：未做对账。",
    counts: { returned: 0, total: 0, truncated: false },
  });
  assert.equal(resolveCardSummary(parsed, "fallback"), copy);
  assert.equal(formatEnvelopeOut(parsed).split("\n").at(-1), copy);
}
const tallied = wireEnvelope("plan_cross_check", {
  findings: [],
  finding_ids: ["pc-1", "pc-2", "pc-3"],
  summary_counts: { ...ZERO_COUNTS, consistent: 2, deviation: 1, p2: 1 },
});
assert.equal(resolveCardSummary(tallied, "fallback"), "对账 3 条 · 一致 2 · 偏差 1", "ran, but no P0/P1 cards");
const refused = wireEnvelope("ui_show_plan_check", {
  plan_filename: "混凝土工程施工方案.docx",
  original_name: "混凝土工程施工方案.docx",
  inbox_entry_id: "inbox:reference:a",
  summary_counts: ZERO_COUNTS,
}, { status: "empty" });
assert.equal(resolveCardSummary(refused, "fallback"), PLAN_CHECK_NOT_OPENED_COPY);
assert.equal(formatEnvelopeOut(refused), PLAN_CHECK_NOT_OPENED_COPY);
const missingPlan = parseToolEnvelope(JSON.stringify({
  ok: false,
  status: "error",
  capability_id: "ui_show_plan_check",
  summary: "所选择的文档不存在",
  data: {},
  error: { code: "not_found", message: "所选择的文档不存在", recovery_hint: "先调用 plan.list 查看方案。" },
}));
assert.equal(formatEnvelopeOut(missingPlan), ["未找到", "先调用 plan.list 查看方案。", PLAN_NOT_RECONCILED_COPY].join("\n"));
const opened = wireEnvelope("ui_show_plan_check", {
  original_name: "混凝土工程施工方案.docx",
  summary_counts: ZERO_COUNTS,
  display_state: { queued: true, delivered: true, finding_count: 0 },
}, { status: "empty" });
assert.equal(resolveCardSummary(opened, "fallback"), "混凝土工程施工方案.docx · 0 条核对");

// A brace in the summary line must not hide the envelope.
const bracedRaw = [
  "记录 {BPB01} 相关问题 1 条。",
  JSON.stringify({ ok: true, status: "ok", capability_id: "review_findings_record", summary: "记录 {BPB01}", data: {} }, null, 2),
].join("\n");
assert.equal(parseToolEnvelope(bracedRaw)?.capabilityId, "review.findings.record");

const recorded = wireEnvelope("review_findings_record", {
  recorded: [
    {
      finding_id: "rf-1",
      title: "方案未写明 BPB01 筏板厚度 600mm",
      severity: "high",
      drawing_ids: ["6D8D4"],
      drawing_numbers: { "6D8D4": "06/33" },
      resolved_handles: ["6B8DC"],
      unresolved_handles: [],
    },
    {
      finding_id: "rf-2",
      title: "后浇带位置与图纸不符",
      severity: "critical",
      drawing_ids: ["6D8D4", "7A1"],
      drawing_numbers: { "6D8D4": "06/33" },
      resolved_handles: ["A8257"],
      unresolved_handles: ["FFFF"],
    },
    {
      finding_id: "rf-3",
      title: "柱表与平面柱编号核对",
      severity: "low",
      drawing_ids: ["57C41"],
      unresolved_handles: [],
      unresolved_count: 3,
    },
  ],
  rejected: [
    { index: 3, reason: "quote_not_found" },
    { index: 4, reason: "duplicate_in_call" },
    { pending_key: "PK35VQ", reason: "pending_key_unknown" },
  ],
  withdrawn: [],
  open_count: 5,
});
assert.ok(recorded);
const recordOut = formatEnvelopeOut(recorded).split("\n");
assert.equal(resolveCardSummary(recorded, "fallback"), "记录 3 条 · 拒绝 3 条 · 严重 1 · 高 1 · 低 1 · 未关闭共 5 条");
assert.ok(recordOut.includes("[高] 方案未写明 BPB01 筏板厚度 600mm · 06/33"));
assert.ok(recordOut.includes("[严重] 后浇带位置与图纸不符 · 06/33、7A1 · 1 个引用未定位"), "a sheet without a number keeps its id");
assert.ok(recordOut.includes("[低] 柱表与平面柱编号核对 · 57C41 · 3 个引用未定位"));
assert.ok(recordOut.includes("第 4 条未记录：方案原文未找到"));
assert.ok(recordOut.includes("第 5 条未记录：与本次调用中的另一条重复"));
assert.ok(recordOut.includes("待记项 PK35VQ 未记录：清单里没有这个编号"));
assert.deepEqual(new Map(sheetNumbersFromEnvelope(recorded)), new Map([["6D8D4", "06/33"]]));

const listed = wireEnvelope("review_findings_list", {
  findings: [
    {
      finding_id: "rf-1",
      title: "方案未写明 BPB01 筏板厚度 600mm",
      label: "筏板厚度",
      severity: "high",
      category: "missing_in_plan",
      plan_anchor: { section: "3.1混凝土质量要求", quote: "基础筏板属大体积混凝土" },
      evidence: [
        { drawing_id: "6D8D4", drawing_title: "水池处筏板基础底板配筋图", handles: ["6B8DC"] },
        { drawing_id: "6D8D4", drawing_title: "水池处筏板基础底板配筋图", handles: ["A8257"] },
      ],
      status: "open",
    },
    { finding_id: "rf-2", label: "后浇带", severity: "high", category: "drawing_conflict", evidence: [{ drawing_id: "7A1" }] },
    { finding_id: "rf-3", label: "养护", severity: "low", category: "needs_confirmation", evidence: [], status: "withdrawn" },
  ],
});
assert.ok(listed);
assert.equal(resolveCardSummary(listed, "fallback"), "共 3 条 · 高 2 · 低 1");
const listOut = formatEnvelopeOut(listed).split("\n");
assert.ok(listOut.includes("[高] 筏板厚度 · 图纸要求方案未写 · 6D8D4 水池处筏板基础底板配筋图"));
assert.ok(listOut.includes("[高] 后浇带 · 与图纸冲突 · 7A1"));
assert.ok(listOut.includes("[低] 养护 · 证据不足，需人工确认 · 已撤回"));
assert.equal(
  formatReviewLines("review.findings.list", {
    findings: [{ label: "筏板厚度", severity: "high" }],
    counts: { by_severity: { critical: 1, high: 4 }, by_drawing: { "6D8D4": 5 } },
  })[0],
  "共 5 条 · 严重 1 · 高 4",
);
const listedEmpty = wireEnvelope("review_findings_list", { findings: [] }, { status: "empty" });
assert.equal(resolveCardSummary(listedEmpty, "fallback"), REVIEW_EMPTY_COPY["review.findings.list"]);
assert.equal(formatEnvelopeOut(listedEmpty), REVIEW_EMPTY_COPY["review.findings.list"]);

const revealed = wireEnvelope("ui_reveal_findings", {
  display_state: "queued",
  reason_code: null,
  drawing_id: "6D8D4",
  drawing_title: "水池处筏板基础底板配筋图",
  revealed: [{ finding_id: "rf-1", label: "筏板厚度", severity: "high", box_count: 2 }],
  skipped: [
    { finding_id: "rf-9", reason: "evidence_unresolved" },
    { finding_id: "rf-10", reason: "not_found" },
    { finding_id: "rf-11", reason: "withdrawn" },
    { finding_id: "rf-12", reason: "no_evidence_on_drawing" },
  ],
});
assert.ok(revealed);
assert.equal(revealed.status, "ok");
assert.equal(resolveCardSummary(revealed, "fallback"), "图纸 6D8D4 水池处筏板基础底板配筋图 · 标出 1 处");
const revealOut = formatEnvelopeOut(revealed).split("\n");
assert.ok(revealOut.includes("[高] 筏板厚度 · 2 个框"));
assert.ok(revealOut.includes("跳过 1 条问题：图纸证据无法定位"));
assert.ok(revealOut.includes("跳过 1 条问题：问题库中没有这条问题"));
assert.ok(revealOut.includes("跳过 1 条问题：问题已撤回"));
assert.ok(revealOut.includes("跳过 1 条问题：这张图上没有它的证据"));
assert.doesNotMatch(formatEnvelopeOut(revealed), /focus_bbox|boxes|rf-/);
assert.deepEqual(
  formatReviewLines("ui.reveal_findings", {
    display_state: "accepted",
    drawing_id: "6D8D4",
    drawing_number: "06/33",
    revealed: [],
    skipped: [
      { finding_id: "rf-20", reason: "no_evidence_on_drawing" },
      { finding_id: "rf-21", reason: "no_evidence_on_drawing", label: "温控测温缺失" },
      { finding_id: "rf-22", reason: "no_evidence_on_drawing" },
    ],
  }),
  ["图纸 06/33 · 标出 0 处", "跳过 温控测温缺失、2 条问题：这张图上没有它的证据"],
);

const undelivered = wireEnvelope("ui_reveal_findings", {
  display_state: "blocked",
  reason_code: "frontend_not_connected",
  drawing_id: "6D8D4",
  revealed: [],
  skipped: [],
});
assert.ok(undelivered);
assert.equal(undelivered.status, "blocked");
assert.equal(resolveCardSummary(undelivered, "fallback"), "图纸 6D8D4 · 未送达：界面未连接，问题已在库中");
assert.equal(
  formatReviewLines("ui.reveal_findings", { display_state: { delivered: false }, revealed: [] }, ["frontend_not_connected"])[0],
  "未送达：界面未连接，问题已在库中",
);

// A row that names its formal sheet number is cited by it, as the drawings are.
const numbered = wireEnvelope("ui_reveal_findings", {
  display_state: "queued",
  drawing_id: "6D8D4",
  drawing_title: "水池处筏板基础底板配筋图",
  drawing_number: "06/33",
  revealed: [{ finding_id: "rf-1", label: "筏板厚度", severity: "high", box_count: 2 }],
});
assert.equal(resolveCardSummary(numbered, "fallback"), "图纸 06/33 水池处筏板基础底板配筋图 · 标出 1 处");
assert.equal(
  formatReviewLines("review.findings.list", {
    findings: [{
      label: "筏板厚度",
      severity: "high",
      evidence: [{ drawing_id: "6D8D4", drawing_number: "06/33", drawing_title: "水池处筏板基础底板配筋图" }],
    }],
  })[1],
  "[高] 筏板厚度 · 06/33 水池处筏板基础底板配筋图",
);
assert.deepEqual(sheetNumbersFromEnvelope(numbered), [["6D8D4", "06/33"]]);
assert.deepEqual(sheetNumbersFromEnvelope(revealed), [], "no number stated, nothing learned");
assert.deepEqual(
  sheetNumbersFromEnvelope(wireEnvelope("plan_locate", {
    candidates: [{ drawing_id: "170A6", drawing_number: "05/33" }, { drawing_id: "7A1", drawing_number: "7A1" }],
  })),
  [["170A6", "05/33"]],
  "a number equal to the drawing id teaches nothing",
);
assert.deepEqual(
  sheetNumbersFromEnvelope(wireEnvelope("ground_sheet_headers", { items: [{ drawing_id: "9F9", drawing_number: "9F9" }] })),
  [],
  "elsewhere drawing_number is the drawing id, not a sheet number",
);

const documents = wireEnvelope("ui_catalog_documents", {
  plans: [
    {
      inbox_entry_id: "inbox:reference:abc",
      original_name: "混凝土工程施工方案.docx",
      intake_status: "ingested",
      intake_error: null,
      section_count: 12,
      paragraph_count: 300,
      table_count: 4,
      image_count: 6,
      images_transcribed: false,
      fact_ref: "ground.plan-doc:abc@1",
    },
    { original_name: "脚手架方案.docx", intake_status: "failed", intake_error: "docx 解析失败", image_count: 0 },
    { original_name: "模板方案.docx", intake_status: "pending" },
  ],
  drawing_set: { sheet_count: 33, hint: "图纸清单用 ui_catalog_sheets" },
  counts: { plans: 3, ingested: 1 },
});
assert.ok(documents);
assert.equal(resolveCardSummary(documents, "fallback"), "方案文件 3 份 · 已入库 1 份 · 图纸 33 张");
const documentOut = formatEnvelopeOut(documents);
assert.ok(documentOut.split("\n").includes("混凝土工程施工方案.docx · 已入库 · 12 节 · 4 个表格 · 6 张图片未转写"));
assert.ok(documentOut.split("\n").includes("脚手架方案.docx · 入库失败：docx 解析失败"));
assert.ok(documentOut.split("\n").includes("模板方案.docx · 入库中"));
assert.doesNotMatch(documentOut, /fact_ref|ground\.plan-doc/);
assert.equal(
  formatReviewLines("ui.catalog.documents", { plans: [], drawing_set: { sheet_count: 33 } })[0],
  "尚未上传施工方案 · 图纸 33 张",
);

const located = wireEnvelope("plan_locate", {
  plan: {
    paragraph_id: "p-12",
    section: "3.1混凝土质量要求",
    text: "基础筏板属大体积混凝土，浇筑前应编制专项温控措施，分层浇筑并控制内外温差不超过二十五摄氏度。",
  },
  candidates: [{
    drawing_id: "6D8D4",
    drawing_title: "水池处筏板基础底板配筋图",
    fact_ref: "ground.annotation:hidden@1",
    property: "thickness",
    value: { raw: "600", unit: "mm" },
    raw_text: "筏板混凝土等级C35，厚度为600mm",
    handles: ["6B8DC"],
    match: "term",
  }],
});
assert.ok(located);
const locateSummary = resolveCardSummary(located, "fallback");
assert.match(locateSummary, /^候选图纸 1 处 · 方案 3\.1混凝土质量要求 「基础筏板属大体积混凝土/);
assert.match(locateSummary, /…」$/);
const locateOut = formatEnvelopeOut(located);
assert.ok(locateOut.split("\n").includes(
  "6D8D4 水池处筏板基础底板配筋图 · thickness · 600 mm · 图纸「筏板混凝土等级C35，厚度为600mm」 · 术语命中",
));
assert.doesNotMatch(locateOut, /fact_ref|ground\.annotation|6B8DC/);
const locatedEmpty = wireEnvelope("plan_locate", { plan: {}, candidates: [] }, { status: "empty" });
assert.equal(resolveCardSummary(locatedEmpty, "fallback"), REVIEW_EMPTY_COPY["plan.locate"]);

assert.equal(
  summarizeToolArgs("review_findings_record", JSON.stringify({ findings: [{}, {}], withdraw_finding_ids: ["rf-1"] })),
  "记录 2 条 · 撤回 1 条",
);
assert.equal(
  summarizeToolArgs("ui_reveal_findings", JSON.stringify({ drawing_id: "6D8D4", finding_ids: ["rf-1"] })),
  "图纸 6D8D4 · 1 条问题",
);
assert.equal(summarizeToolArgs("plan_search", JSON.stringify({ query: "KL1" })), "");
assert.equal(summarizeToolArgs("review_findings_record", "{not json"), "");

// The chip reads in Chinese; a truncated page says what is left, not that something broke.
for (const [status, label] of [
  ["ok", "完成"], ["empty", "无结果"], ["error", "出错"], ["blocked", "受阻"],
  ["unavailable", "不可用"], ["accepted", "已送达"], ["truncated", "还有更多"], ["stale", "stale"],
]) assert.equal(statusChipLabel(status), label, status);
const readPage = wireEnvelope("plan_read", {
  inbox_entry_id: "inbox:reference:a",
  blocks: [],
  page: { offset: 0, limit: 40, returned: 40, total: 591, next_offset: 40 },
}, {
  status: "truncated",
  counts: { returned: 40, total: 591, truncated: true },
  warnings: ["embedded_images_not_transcribed_by_plan_read"],
});
assert.equal(readPage.nextPage, true);
assert.equal(statusChipLabel("truncated", readPage), "还有下一页");
assert.equal(readPage.countsLine, "40/591 · 还有下一页");
const readOut = formatEnvelopeOut(readPage).split("\n");
assert.deepEqual(readOut.slice(0, 2), ["方案中的图片未转写，本次只读了文字和表格", "40/591 · 还有下一页"]);
const lastPage = wireEnvelope("plan_read", { page: { offset: 560, next_offset: null } }, { counts: { returned: 31, total: 591 } });
assert.equal(lastPage.nextPage, false);
assert.equal(lastPage.countsLine, "31/591");
const slabPage = wireEnvelope("extract_slab_extractor", { items: [] }, {
  status: "truncated",
  page: { page: 1, limit: 20, next: 2 },
  counts: { returned: 20, total: 57, truncated: true },
});
assert.equal(statusChipLabel("truncated", slabPage), "还有下一页");
const nextPageRow = wireEnvelope("ground_browse", { items: [], next_page: 2 }, { status: "truncated" });
assert.equal(statusChipLabel("truncated", nextPageRow), "还有下一页");
const cutSearch = wireEnvelope("plan_search", { hits: [] }, {
  status: "truncated",
  counts: { returned: 12, total: 30, truncated: true },
});
assert.equal(statusChipLabel("truncated", cutSearch), "还有更多");
assert.equal(cutSearch.countsLine, "12/30 · 还有更多");

// Warnings: known codes in Chinese (bare or inside a sentence), a "code：说明" tag dropped, unknown codes kept.
assert.equal(warningText("frontend_not_connected"), "界面未连接");
assert.equal(warningText("部分问题被拒绝：#1 quote_not_found；#3 evidence_unresolved"), "部分问题被拒绝：#1 方案原文未找到；#3 图纸证据无法定位");
assert.equal(warningText("部分问题被拒绝：#2 absence_contradicted"), "部分问题被拒绝：#2 图纸上查到了所说的对象");
assert.equal(warningText("index_rebuild_required：Ground 索引需要整库重建。"), "Ground 索引需要整库重建。");
assert.equal(warningText("brand_new_code"), "brand_new_code");
assert.equal(warningText("hint=handle_absent_from_sheet 所问句柄不在本图。"), "hint=handle_absent_from_sheet 所问句柄不在本图。");
assert.equal(warningText("limit 40 超过每页上限 20，已按 20 返回。"), "limit 40 超过每页上限 20，已按 20 返回。");
assert.equal(
  warningText("focus_finding_id 不在本次标注中，改为聚焦全部框：rf-588fac38dfa2"),
  "指定聚焦的问题不在本次标注中，已改为聚焦全部框",
);
const undeliveredOut = formatEnvelopeOut(wireEnvelope("ui_reveal_findings", {
  display_state: "blocked",
  reason_code: "frontend_not_connected",
  drawing_id: "6D8D4",
  drawing_number: "06/33",
  revealed: [],
  skipped: [],
}, { status: "blocked", warnings: ["frontend_not_connected"] }));
assert.equal(undeliveredOut, "图纸 06/33 · 未送达：界面未连接，问题已在库中", "the reason is said once");
assert.equal(
  formatEnvelopeOut(wireEnvelope("ground_query", { facts: [] }, { warnings: ["partial_not_found", "brand_new_code"] })).split("\n").slice(0, 2).join("\n"),
  "部分引用在图纸事实中找不到\nbrand_new_code",
);

// Error codes read in Chinese on the card; the raw code stays on the envelope.
const badArgs = parseToolEnvelope(JSON.stringify({
  ok: false,
  status: "error",
  capability_id: "plan.read",
  summary: "参数错误",
  error: { code: "invalid_args", message: "offset 越界", recovery_hint: "offset 取 0–590。" },
}));
assert.equal(badArgs.errorCode, "invalid_args");
assert.equal(formatEnvelopeOut(badArgs), "参数不合法\noffset 取 0–590。", "a failed read never says the plan lacks the content");
assert.equal(errorCodeLabel("repeated_identical_call"), "重复的相同调用");
assert.equal(errorCodeLabel("brand_new_code"), "brand_new_code");

// plan.list parse status in Chinese.
const planList = wireEnvelope("plan_list", {
  documents: [
    { original_name: "混凝土工程施工方案.docx", parse_status: "partial", param_count: 18 },
    { original_name: "模板方案.docx", parse_status: "ok", param_count: 0 },
    { original_name: "脚手架方案.docx", parse_status: "failed" },
  ],
});
assert.deepEqual(formatEnvelopeOut(planList).split("\n"), [
  "混凝土工程施工方案.docx · 部分解析 · 18 条参数",
  "模板方案.docx · 已解析 · 0 条参数",
  "脚手架方案.docx · 解析失败",
]);

// Picked columns and slabs (WP-G Ground facts) read in Chinese; previews as the real project returns them.
function memberHit(preview, role = "primary") {
  return { object_revision_ref: "", source: "ground_fact", mapped_type: preview.object_type, role, preview };
}
function scheduleRowHit(elevation, rebar, linkedVia, relation) {
  return memberHit({
    object_type: "schedule_row", fact_kind: "schedule_row", fact_ref: "ground.schedule-row:a1196a89@1",
    kind: "column_schedule_row", mark: "KZ-1", section: "700x700", elevation_range: elevation, rebar_text: rebar,
    drawing_id: "38616", formal_number: "12/33", style: "section_detail", state: "parsed",
    linked_via: linkedVia, ...(relation ? { relation } : {}),
  }, "related");
}
const NO_CARD = "hint=ground_fact_hits_have_no_object_card";
const kz1Pick = resolveEnvelope([
  memberHit({
    object_type: "column", fact_kind: "column_instance", fact_ref: "ground.column-instance:f34b9cf2@1",
    label: "柱 KZ-1", drawing_id: "57C41", formal_number: "08/33", view_title: "基础顶面至标高7.750m柱平面定位图",
    mark: "KZ-1", mark_key: "KZ1", mark_state: "bound_adjacent", section: "700x700", section_status: "measured",
    grid: "1/A", grid_offset_mm: [110.0, 110.0], elevation_range: "基础顶面至标高7.750m",
    schedule_agreement: "agree", notes: ["此柱箍筋全高加密(楼梯四角处)"], flags: [], confidence_class: "high",
  }),
  scheduleRowHit("基础顶面 - (-0.050)", "16%%13925 φ10@100", "column_instance", "overlap"),
  scheduleRowHit("7.750 - 22.450", "16%%13920 φ10@100", "member_mark"),
], [NO_CARD]);
const kz1Line = "柱 KZ-1 · 08/33 · 截面 700×700 · 轴网 1/A（偏心 x 110、y 110） · 标高段 基础顶面至标高7.750m · 柱表一致";
assert.equal(resolveCardSummary(kz1Pick, "fallback"), kz1Line);
assert.deepEqual(formatEnvelopeOut(kz1Pick).split("\n"), [
  "以下是从图纸读出的事实，还没有对应的构件卡片",
  "3/3",
  kz1Line,
  "  附注：此柱箍筋全高加密(楼梯四角处)",
  "柱表 KZ-1 · 12/33 · 标高 基础顶面 - (-0.050) · 截面 700×700 · 配筋 16Φ25 φ10@100 · 所点柱所在标高段",
  "柱表 KZ-1 · 12/33 · 标高 7.750 - 22.450 · 截面 700×700 · 配筋 16Φ20 φ10@100 · 同柱号的其他标高段",
]);
const offGrid = formatSelectionHitLines({ hits: [memberHit({
  object_type: "column", fact_kind: "column_instance", label: "柱（无柱号）", formal_number: "33/33",
  mark_state: "ambiguous", section: "", section_status: "unit_unresolved", grid_status: "axes_unlabeled",
  flags: ["outline_from_line_loop", "brand_new_flag"], confidence_class: "low",
})] });
assert.deepEqual(offGrid, [
  "柱（无柱号） · 33/33 · 截面未读出（图纸比例未定） · 轴网未定位（轴线没有轴号） · 柱号归属有歧义 · 低置信度",
  "  读图提示：轮廓由散线围成、brand_new_flag",
]);

const panelPick = resolveEnvelope([memberHit({
  object_type: "slab", fact_kind: "slab_panel", fact_ref: "ground.slab-panel:8decc530@1",
  label: "板区格 9-10/D-E", drawing_id: "170A6", formal_number: "16/33", panel_key: "g:9-10/D-E#2",
  classification: "slab", thickness_mm: 120.0, thickness_mm_basis: "sheet_note_default",
  thickness_mm_raw: "平面图中未特殊注明的现浇板厚均为120", thickness_mm_pending: [],
  top_elevation_m: 4.15, top_elevation_m_basis: "sheet_note_default", top_elevation_m_raw: "现浇板面结构标高4.150",
  top_elevation_m_pending: ["卫生间:4.100（范围未在本图标出）"],
  size_mm: [8085.0, 3000.0], area_m2: 24.255, grid_bay: "9-10/D-E",
  rebar_bottom: ["φ8@200 x", "φ8@150 y"], rebar_top: ["φ8@180 x", "φ10@100 y"], local_texts: [],
  confidence_class: "medium", adopted_via: "click_inside",
})], [
  "hint=requested_handle_not_found_answer_is_the_member_under_the_click handle FFFFF was not found on drawing 170A6; "
    + "the answer is the member the click landed inside. " + NO_CARD,
]);
const panelLine = "板区格 9-10/D-E · 16/33 · 板厚 120（图纸默认说明） · 板面标高 4.150（图纸默认说明）";
assert.equal(resolveCardSummary(panelPick, "fallback"), panelLine);
assert.deepEqual(formatEnvelopeOut(panelPick).split("\n"), [
  "所点图元没有对应的图纸事实，给出的是点击位置所在的构件；以下是从图纸读出的事实，还没有对应的构件卡片",
  "1/1",
  panelLine,
  "  板厚原文「平面图中未特殊注明的现浇板厚均为120」",
  "  板面标高原文「现浇板面结构标高4.150」",
  "  板面标高待定例外：卫生间:4.100（范围未在本图标出）",
  "  尺寸 8085×3000 · 面积 24.255 m² · 底筋 φ8@200 x、φ8@150 y · 面筋 φ8@180 x、φ10@100 y",
]);
const hallPick = resolveEnvelope([memberHit({
  object_type: "slab", fact_kind: "slab_panel", label: "板区格 1-9/A-G（无板）", drawing_id: "170A6",
  formal_number: "16/33", classification: "void", void_reasons: ["h_zero", "hole_symbol"],
  size_mm: [78785.0, 55880.0], area_m2: 4277.115, grid_bay: "1-9/A-G", rebar_bottom: [], rebar_top: [],
  local_texts: ["h=0"], confidence_class: "high",
})], [NO_CARD]);
assert.equal(resolveCardSummary(hallPick, "fallback"), "板区格 1-9/A-G（无板） · 16/33 · 无板：标注 h=0、洞口符号");
assert.deepEqual(formatEnvelopeOut(hallPick).split("\n").slice(2), [
  "板区格 1-9/A-G（无板） · 16/33 · 无板：标注 h=0、洞口符号",
  "  尺寸 78785×55880 · 面积 4277.115 m²",
  "  区格内文字「h=0」",
]);
// An unresolved panel says why and skips the quantities it did not apply.
assert.deepEqual(formatSelectionHitLines({ hits: [memberHit({
  object_type: "slab", fact_kind: "slab_panel", label: "板区格 9-10/B-C（未定）", formal_number: "16/33",
  classification: "unresolved", unresolved_reason: "near_strip_width",
  thickness_mm: null, thickness_mm_basis: "missing", thickness_mm_reason: "classification_unresolved",
  top_elevation_m: null, top_elevation_m_basis: "missing", top_elevation_m_reason: "classification_unresolved",
  size_mm: [980.0, 650.0], area_m2: 0.637, rebar_bottom: ["φ8@200 x"], rebar_top: ["φ8@180 x"], confidence_class: "low",
})] }), [
  "板区格 9-10/B-C（未定） · 16/33 · 未定：宽 600–700 mm，可能是宽梁",
  "  尺寸 980×650 · 面积 0.637 m² · 底筋 φ8@200 x · 面筋 φ8@180 x",
]);
// A slab whose value is missing says so, with the range the sheet allows.
assert.equal(formatSelectionHitLines({ hits: [memberHit({
  object_type: "slab", fact_kind: "slab_panel", label: "板区格 2-3/A-B", formal_number: "29/33", classification: "slab",
  thickness_mm: 120, thickness_mm_basis: "sheet_note_default",
  top_elevation_m: null, top_elevation_m_basis: "missing", top_elevation_m_reason: "only_scoped_clauses",
  top_elevation_m_range: [26.2, 28.25],
})] })[0], "板区格 2-3/A-B · 29/33 · 板厚 120（图纸默认说明） · 板面标高 26.200～28.250（说明只给了分区的值）");

const raftPreview = {
  object_type: "slab", fact_kind: "slab_instance", fact_ref: "ground.slab-instance:81c035df@1",
  label: "筏板 BPB01", mark: "BPB01", slab_kind: "raft", drawing_id: "6D8D4", formal_number: "06/33",
  source_drawing_id: "6DC25", source_formal_number: "05/33", occurrences: ["05/33", "06/33"],
  matched_by: "same_axis_relative_outline",
  thickness_mm: 600.0, thickness_mm_status: "corroborated", thickness_mm_conflicts: [],
  bottom_elevation_m: -3.1, bottom_elevation_m_status: "corroborated",
  top_elevation_m: -2.5, top_elevation_m_status: "derived",
  concrete: "C35", concrete_status: "corroborated",
  impermeability: null, impermeability_status: "conflict",
  impermeability_conflicts: ["P6：外墙(外围柱)等与土壤接触处混凝土抗渗等级P6", "P8：混凝土:C35;抗渗等级:P8"],
  size_mm: [52400.0, 27900.0], grid: "3-8/C-E", confidence_class: "medium", adopted_via: "click_inside",
};
const raftLine = "筏板 BPB01 · 06/33（编号注在 05/33） · 板厚 600（多处一致） · 板底标高 -3.100（多处一致） · "
  + "板面标高 -2.500（推算） · 混凝土等级 C35（多处一致） · 抗渗等级 冲突";
const raftPick = resolveEnvelope([memberHit(raftPreview)], [NO_CARD]);
assert.equal(resolveCardSummary(raftPick, "fallback"), raftLine);
assert.deepEqual(formatEnvelopeOut(raftPick).split("\n").slice(2), [
  raftLine,
  "  抗渗等级冲突：P6「外墙(外围柱)等与土壤接触处混凝土抗渗等级P6」／P8「混凝土:C35;抗渗等级:P8」",
  "  出现在 05/33、06/33（本图按同轴网位置的同形轮廓认出） · 轴网 3-8/C-E · 尺寸 52400×27900",
]);
const { source_drawing_id: _source, source_formal_number: _number, ...onOwnSheet } = raftPreview;
assert.match(
  formatSelectionHitLines({ hits: [memberHit({ ...onOwnSheet, formal_number: "05/33", matched_by: "mark_leader", concrete_status: "missing", concrete: null })] })[0],
  /^筏板 BPB01 · 05\/33 · 板厚 600（多处一致） · .* · 抗渗等级 冲突 · 未读到混凝土等级$/,
);

assert.deepEqual(formatSelectionHitLines({ hits: [memberHit({
  object_type: "slab_field", fact_kind: "slab_field", label: "板说明", formal_number: "29/33",
  view_title: "楼梯、电梯机房屋面现浇板配筋图", default_thickness_mm: 120.0,
  default_thickness_mm_raw: "平面图中未特殊注明的现浇板厚均为120",
  exceptions: ["9-10轴楼梯电梯楼面结构标高28.250"], missing: ["top_elevation_m: only_scoped_clauses"],
  status: "defaults_found", panel_counts: { slab: 17, void: 2, unresolved: 1, total: 20 },
})] }), [
  "板说明 · 29/33 楼梯、电梯机房屋面现浇板配筋图 · 默认板厚 120 · 区格 板 17、无板 2、未定 1",
  "  板厚原文「平面图中未特殊注明的现浇板厚均为120」",
  "  例外：9-10轴楼梯电梯楼面结构标高28.250",
  "  未给默认值：板面标高（说明只给了分区的值）",
]);
// Axis picks keep the generic line the axis tests above pin.
assert.match(formatSelectionHitLines({ hits: [groundHit("3", "primary")] })[0], /^Ground axis（无参数卡）：label=3/);

// Selection hints: known ones in Chinese, the not-yet-extracted one keeps its Chinese note, unknown ones as they are.
assert.equal(warningText(NO_CARD), "以下是从图纸读出的事实，还没有对应的构件卡片");
assert.equal(
  warningText("hint=column_slab_facts_not_extracted_for_this_drawing 16/33（170A6）的板还没提取进 Ground。 " + NO_CARD),
  "16/33（170A6）的板还没提取进 Ground；以下是从图纸读出的事实，还没有对应的构件卡片",
);
assert.equal(
  warningText("hint=handle_absent_from_sheet 所问句柄不在本图。 " + NO_CARD),
  "hint=handle_absent_from_sheet 所问句柄不在本图；以下是从图纸读出的事实，还没有对应的构件卡片",
);

// Property names read in Chinese on drawing-evidence, full-review and locate lines; unknown names stay.
const evidence = wireEnvelope("review_drawing_evidence_for_plan", { drawing_evidence: [
  {
    property: "concrete_admixture", value: { raw: "掺入微膨胀剂", normalized: { name: "微膨胀剂" } },
    raw_text: "7.为提高防水混凝土的抗渗防裂性能,应掺入微膨胀剂.",
    source: { drawing_number: "6D8D4", formal_drawing_number: "06/33", drawing_title: "水池处筏板基础底板配筋图" },
  },
  { property: "construction_joint_presence", value: { raw: "施工缝" }, raw_text: "外墙墙体施工缝做法详施工总说明.", source: { drawing_number: "6D8D4" } },
  { property: "durability.concrete_cover", value: { raw: "25mm", normalized: 25, unit: "mm" }, raw_text: "保护层厚度为25mm." },
  { property: "brand_new_property", value: "X", raw_text: "原文" },
] });
assert.deepEqual(formatEnvelopeOut(evidence).split("\n"), [
  "混凝土外加剂 · 掺入微膨胀剂 · 图纸 06/33「7.为提高防水混凝土的抗渗防裂性能,应掺入微膨胀剂.」",
  "施工缝 · 图纸 6D8D4「外墙墙体施工缝做法详施工总说明.」",
  "保护层厚度 · 25mm · 图纸「保护层厚度为25mm.」",
  "brand_new_property · X · 图纸「原文」",
]);
const fullReview = wireEnvelope("review_full_plan_against_drawings", { findings: [
  { priority: "P1", property: "construction.curing", classification: "scheme_internal_conflict" },
  {
    priority: "insufficient", property: "durability.impermeability_grade", provisional_classification: "unresolved",
    drawing_fact: { source: { drawing_number: "8456C", formal_drawing_number: "02/33" } },
  },
  { priority: "P0", property: "rule.raw", classification: "direct_conflict" },
] });
assert.deepEqual(formatEnvelopeOut(fullReview).split("\n"), [
  "P1 · 养护 · 方案内部矛盾 · 模型终审",
  "证据不足 · 抗渗等级 · 未定 · 图纸 02/33 · 模型终审",
  "P0 · 未归类条文 · 直接冲突 · 模型终审",
]);
assert.ok(formatEnvelopeOut(wireEnvelope("plan_locate", { plan: {}, candidates: [{
  drawing_id: "6D8D4", formal_number: "06/33", property: "material.concrete.grade", value: "C35", raw_text: "筏板混凝土等级C35", match: "term",
}] })).includes(" · 混凝土强度等级 · C35 · 图纸「筏板混凝土等级C35」 · 术语命中"));

// Extractor cards: Chinese item lines instead of the JSON preview (result_kind, counts…).
const slabFields = wireEnvelope("extract_slab_extractor", {
  result_kind: "fields",
  counts: { fields: 2 },
  items: [
    {
      fact_ref: "ground.slab-field:2ecf3cd3@1", drawing: "16/33", title: "标高4.150m处现浇板配筋图", status: "defaults_found",
      default_thickness_mm: 120.0, thickness_text: "平面图中未特殊注明的现浇板厚均为120", default_top_elevation_m: 4.15,
      elevation_kind: "structural", panel_counts: { slab: 15, void: 10, unresolved: 1, total: 26 }, confidence: "high",
    },
    {
      fact_ref: "ground.slab-field:aa11@1", drawing: "29/33", view: "楼梯、电梯机房屋面现浇板配筋图", title: "楼梯、电梯机房屋面现浇板配筋图",
      default_thickness_mm: 120.0, default_top_elevation_m: null,
      exceptions: [
        { quantity: "top_elevation_m", value: 26.2, binding: "axis_range_located", applies: false, text: "1-2轴楼梯电梯屋面为建筑找坡标高26.200" },
        { quantity: "top_elevation_m", value: 7.7, binding: "scope_unlocated", text: "卫生间:7.700" },
      ],
      missing: ["top_elevation_m：only_scoped_clauses"],
      statements: ["slope_method：屋面采用结构找坡"],
      conflicts: [{ quantity: "thickness_mm", values: ["120（板厚120）", "150（板厚150）"] }],
      panel_counts: { slab: 17, void: 2, unresolved: 1, total: 20 },
    },
  ],
});
const slabFieldsOut = formatEnvelopeOut(slabFields);
assert.deepEqual(slabFieldsOut.split("\n"), [
  "16/33 标高4.150m处现浇板配筋图 · 默认板厚 120 · 默认板面标高 4.150 · 区格 板 15、无板 10、未定 1",
  "29/33 楼梯、电梯机房屋面现浇板配筋图 · 默认板厚 120 · 区格 板 17、无板 2、未定 1",
  "  例外：1-2轴楼梯电梯屋面为建筑找坡标高26.200（非结构板面标高，未套用）；卫生间:7.700（范围未在本图标出）",
  "  未给默认值：板面标高（说明只给了分区的值）",
  "  板厚说法冲突：120（板厚120）／150（板厚150）",
  "  另注：屋面采用结构找坡",
]);
assert.doesNotMatch(slabFieldsOut, /result_kind|fact_ref|"counts"/);
assert.equal(resolveCardSummary(slabFields, "fallback"), "完成。", "the title stays the backend summary");
assert.deepEqual(formatExtractLines("extract.slab_extractor", {
  result_kind: "panels",
  card_defaults: { thickness_basis: "sheet_note_default", top_basis: "sheet_note_default" },
  items: [
    {
      fact_ref: "ground.slab-panel:748ea1a7@1", drawing: "16/33", bay: "1~9/A~G", classification: "void",
      cues: "h_zero+hole_symbol", void_reasons: "h_zero+hole_symbol", thickness_basis: "not_applicable",
      top_basis: "not_applicable", size_mm: "78785x55880", area_m2: 4277.115, texts: ["h=0"], confidence: "high",
    },
    {
      fact_ref: "ground.slab-panel:0e4b@1", drawing: "16/33", bay: "9~10/F~G", classification: "slab",
      thickness_mm: 120.0, top_elevation_m: 4.15, size_mm: "3115x4250",
      bottom_rebar: "x: φ8@150；y: φ8@150", top_rebar: "x: φ8@180；y: φ10@100", confidence: "medium",
    },
    {
      fact_ref: "ground.slab-panel:3c3a@1", drawing: "16/33", bay: "9~10/B~C", classification: "unresolved",
      reason: "near_strip_width", thickness_basis: "missing", top_basis: "missing",
      candidates: ["120（sheet_note_default）", "4.15（sheet_note_default）"], size_mm: "980x650", confidence: "low",
    },
  ],
}), [
  "16/33 区格 1~9/A~G · 无板：标注 h=0、洞口符号 · 尺寸 78785×55880 · 文字「h=0」",
  "16/33 区格 9~10/F~G · 板厚 120（图纸默认说明） · 板面标高 4.150（图纸默认说明） · 尺寸 3115×4250 · "
    + "底筋 x: φ8@150；y: φ8@150 · 面筋 x: φ8@180；y: φ10@100",
  "16/33 区格 9~10/B~C · 未定：宽 600–700 mm，可能是宽梁 · 尺寸 980×650 · 低置信度",
  "  未取定，候选：120（图纸默认说明）、4.15（图纸默认说明）",
]);
assert.deepEqual(formatExtractLines("extract.slab_extractor", { result_kind: "instances", items: [{
  fact_ref: "ground.slab-instance:81c035df@1", mark: "BPB01", slab_kind: "raft", drawing: "05/33",
  thickness_mm: 600.0, bottom_elevation_m: -3.1, top_elevation_m: -2.5, concrete: "C35",
  evidence: ["板厚 600：BPB01 h=600（另 1 处一致：06/33）", "抗渗等级 冲突：P6（06/33 …）／P8（06/33 …）"],
  size_mm: "52400x27900", grid: "3~8/C~E",
  occurrences: ["05/33 mark_leader：80B46、80B47", "06/33 same_axis_relative_outline：81432"],
  rebar: "φ18@100、φ14@100", confidence: "medium", mark_handle: "6EE95",
}] }), [
  "筏板 BPB01 · 05/33 · 板厚 600 · 板底标高 -3.100 · 板面标高 -2.500 · 混凝土等级 C35",
  "  板厚 600：BPB01 h=600（另 1 处一致：06/33）",
  "  抗渗等级 冲突：P6（06/33 …）／P8（06/33 …）",
  "  出现在 05/33、06/33 · 轴网 3~8/C~E · 尺寸 52400×27900 · 配筋 φ18@100、φ14@100",
]);
assert.deepEqual(formatExtractLines("extract.column_extractor", { result_kind: "instances", items: [{
  fact_ref: "ground.column-instance:f34b9cf2@1", drawing: "08/33", mark: "KZ-1", mark_state: "bound_adjacent",
  grid: "1/A", offset_mm: [110.0, 110.0], section_mm: "700x700", elevation: "基础顶面至标高7.750m",
  schedule: "agree", schedule_rows: "12/33:4DDBC、12/33:4DE05", notes: ["此柱箍筋全高加密(楼梯四角处)"], confidence: "high",
}, {
  fact_ref: "ground.column-instance:9a@1", drawing: "11/33", mark: "LZ-36", grid: "2/C", offset_mm: [0, 0],
  section_mm: "400x400", schedule: "mark_alias_conflict", alias_conflict: ["平面 LZ-36 / 柱表 KZ-36"], confidence: "medium",
}] }), [
  "08/33 柱 KZ-1 · 截面 700×700 · 轴网 1/A（偏心 x 110、y 110） · 标高段 基础顶面至标高7.750m · 柱表一致",
  "  附注：此柱箍筋全高加密(楼梯四角处)",
  "11/33 柱 LZ-36 · 截面 400×400 · 轴网 2/C · 柱表里柱号写法不同",
  "  柱号写法不同：平面 LZ-36 / 柱表 KZ-36",
]);
assert.deepEqual(formatExtractLines("extract.column_extractor", { result_kind: "schedule_rows", items: [{
  fact_ref: "ground.schedule-row:a1196a89@1", drawing: "12/33", mark: "KZ-1", elevation: "基础顶面 - (-0.050)",
  section_mm: "700x700", longitudinal: "16%%13925（16 根 d25）", stirrup: "φ10@100", detail_check: "conflict",
}] }), ["12/33 柱表 KZ-1 · 标高 基础顶面 - (-0.050) · 截面 700×700 · 纵筋 16Φ25（16 根 d25） · 箍筋 φ10@100 · 截面与大样不一致"]);
assert.deepEqual(formatExtractLines("extract.column_extractor", { result_kind: "types", items: [{
  mark: "KZ-1", source: "table", elevation: "7.750 - 22.450", section_mm: "700x700",
  longitudinal: "16%%13920", stirrup: "%%13210@100", drawings: ["12/33"], instances: 2,
}] }), ["柱 KZ-1 · 标高 7.750 - 22.450 · 截面 700×700 · 纵筋 16Φ20 · 箍筋 Φ10@100 · 柱表在 12/33"]);
// Shear walls: each line says whether code verified the model's reading (已核对) or it is a clue (待核对).
assert.deepEqual(formatExtractLines("extract.structure_wall_band_extractor", {
  items: [
    { category: "墙身", mark: "Q-1", drawing: "07/33", thickness_mm: 300, run_start: { grid: "3/C" }, run_end: { grid: "4/C" },
      model_check: "一致", verification_label: "模型识别·已核对" },
    { category: "墙柱", mark: "YBZ-9", drawing: "07/33", size_x_mm: 1175, size_y_mm: 750, shape: "T形", grid: "8/D",
      verification_label: "模型识别·已核对" },
    { category: "墙身", mark: null, drawing: "05/33", thickness_mm: 300, run_start: { grid: "1/A" }, run_end: { grid: "2/A" },
      verification_label: "模型识别·待核对" },
  ],
  table_rows: [{ category: "表格行", mark: "Q-1(2排)", drawing: "07/33", verification_label: "模型识别·已核对" }],
}), [
  "墙身 Q-1 · 07/33 · 墙厚 300 · 3/C～4/C · 与规则墙厚带一致 · 模型识别·已核对",
  "墙柱 YBZ-9 · 07/33 · 截面 1175×750 · T形 · 8/D 附近 · 模型识别·已核对",
  "墙身 · 05/33 · 墙厚 300 · 1/A～2/A · 模型识别·待核对",
  "表格行 Q-1(2排) · 07/33 · 模型识别·已核对",
]);
// Values taken from other drawings name where they were read; a conflict gives no value and lists every
// statement; unsettled attributes keep the backend's words.
assert.deepEqual(formatExtractLines("extract.slab_extractor", {
  result_kind: "instances",
  items: [{ fact_ref: "ground.slab-instance:81@1", mark: "BPB01", slab_kind: "raft", drawing: "05/33", thickness_mm: 600.0 }],
  counts: { gaps: { candidates_found: 1, unresolved: 2 } },
  cross_sheet_values: [
    {
      text: "垫层混凝土 C15（01/33）", property: "cushion.concrete.grade", status: "resolved", value: "C15",
      source_formal_number: "01/33", also_on: ["04/33"], provenance: "cross_sheet", value_ref: "ground.cross-sheet-value:1@1",
      applies_to: "第 1 条",
    },
    {
      text: "抗渗等级 多处说法不一，待确认（01/33、06/33）", property: "durability.impermeability_grade", status: "conflict", value: null,
      statements: [
        { drawing: "01/33", value: "P8", text: "±0.0以下P8仅用于电梯基坑处", role: "不同说法", applies: "限定用于别处", handles: ["9415B"] },
        { drawing: "06/33", value: "P6", text: "基础,外墙等与土壤接触处混凝土抗渗等级P6", role: "不同说法", applies: "适用", handles: ["6B8DE"] },
      ],
      provenance: "cross_sheet", basis: "R2.same_attribute", notes: ["总说明未区分单体"], value_ref: "ground.cross-sheet-value:2@1",
      applies_to: "第 1 条",
    },
  ],
  gaps: [
    { attribute: "板面标高", need: "标高名称「基础顶面」", status: "candidates_found", status_text: "有可能相关的说法，适用范围未核实，未采用" },
    { attribute: "配筋", need: "柱表中对应的行", status: "unresolved", status_text: "规则未能判断，不等于图纸没有" },
  ],
}), [
  "筏板 BPB01 · 05/33 · 板厚 600",
  "跨图取值 · 垫层混凝土 C15（01/33） · 另见 04/33 · 适用本页第 1 条",
  "跨图取值 · 抗渗等级 多处说法不一，待确认（01/33、06/33） · 适用本页第 1 条",
  "  01/33 P8 · 「±0.0以下P8仅用于电梯基坑处」 · 不同说法 · 限定用于别处",
  "  06/33 P6 · 「基础,外墙等与土壤接触处混凝土抗渗等级P6」 · 不同说法 · 适用",
  "  总说明未区分单体",
  "未定属性 3 处：板面标高（有可能相关的说法，适用范围未核实，未采用）；配筋（规则未能判断，不等于图纸没有）",
]);
assert.deepEqual(formatExtractLines("extract.column_extractor", { items: [{
  fact_ref: "ground.cross-sheet-value:bf@1", drawing: "08/33", subject: "08/33 柱 KZ-1", text: "混凝土 C40（01/33）",
  property: "material.concrete.grade", status: "resolved", value: "C40", source_formal_number: "01/33", provenance: "cross_sheet",
}] }), ["跨图取值 · 08/33 柱 KZ-1 · 混凝土 C40（01/33）"]);
assert.deepEqual(formatEnvelopeOut(wireEnvelope("review_drawing_evidence_for_plan", { drawing_evidence: [{
  kind: "cross_sheet_value", text: "混凝土 C40（01/33）", property: "material.concrete.grade", status: "resolved", value: "C40",
  raw: "柱、剪力墙C40", source_formal_number: "01/33", provenance: "cross_sheet", subjects_total: 12, fact_count: 12,
  subjects: ["08/33 柱 KZ-1、KZ-2、KZ-3等（共 66 根）", "11/33 柱表行 KZ-33 (-0.050) - 7.750"], fact_ref: "ground.cross-sheet-value:0f@1",
}, {
  kind: "cross_sheet_value", text: "抗渗等级 多处说法不一，待确认（01/33、06/33）", status: "conflict", value: null,
  statements: [{ drawing: "01/33", value: "P8", text: "抗渗等级P8" }, { drawing: "06/33", value: "P6", text: "抗渗等级P6" }],
  subjects: ["05/33 编号板 BPB01"], fact_ref: "ground.cross-sheet-value:7b@1",
}] })).split("\n"), [
  "跨图取值 · 混凝土 C40（01/33） · 用于 08/33 柱 KZ-1、KZ-2、KZ-3等（共 66 根） 等 12 组构件",
  "跨图取值 · 抗渗等级 多处说法不一，待确认（01/33、06/33） · 用于 05/33 编号板 BPB01",
  "  01/33 P8 · 「抗渗等级P8」",
  "  06/33 P6 · 「抗渗等级P6」",
]);
// A value the model proposed for a named level never shows without the caveat; an architectural elevation says so.
const ASSISTED_STAIR_ROOF = {
  name: "楼梯屋面", end: "upper", value_m: 31.6, elevation_kind: "architectural",
  kind_statement: "30/33：9-10轴楼梯电梯屋面为建筑找坡标高31.600", axes: "9-10", provenance: "llm_assisted",
  assist_ref: "assist:structure.level_alias:sha256:a43a@1", note: "模型辅助提案，不是图纸事实",
};
assert.deepEqual(formatExtractLines("extract.column_extractor", { result_kind: "schedule_rows", items: [{
  fact_ref: "ground.schedule-row:6aaf@1", drawing: "13/33", mark: "KZ-28", elevation: "28.250-楼梯屋面",
  unresolved_levels: "楼梯屋面", assisted_levels: [ASSISTED_STAIR_ROOF], section_mm: "500x500",
}, {
  fact_ref: "ground.schedule-row:5988@1", drawing: "12/33", mark: "KZ-15", elevation: "18.850-楼梯屋面", unresolved_levels: "楼梯屋面",
  assist_ambiguous: [{ name: "楼梯屋面", end: "upper", proposals: ["26.200 建筑标高", "26.200 结构标高"], assist_refs: ["a@1", "b@1"] }],
}] }), [
  "13/33 柱表 KZ-28 · 标高 28.250-楼梯屋面 · 截面 500×500",
  "  上端「楼梯屋面」 31.600 · 建筑标高 · 模型辅助提案，不是图纸事实 · 9-10 轴",
  "12/33 柱表 KZ-15 · 标高 18.850-楼梯屋面",
  "  上端「楼梯屋面」：模型辅助提案不一致（26.200 建筑标高／26.200 结构标高），未采用",
]);
// Values a row or a type gives by axis range are said by range, not as a disagreement.
assert.deepEqual(formatExtractLines("extract.column_extractor", { result_kind: "types", items: [{
  mark: "KZ-1", source: "table", elevation: "22.450-楼梯屋面", unresolved_levels: "楼梯屋面", drawings: ["12/33"],
  assisted_levels: [{ ...ASSISTED_STAIR_ROOF, value_m: 26.2, axes: "1-2" }],
}, {
  mark: "KZ-2", source: "table", elevation: "22.450-楼梯屋面", unresolved_levels: "楼梯屋面", drawings: ["12/33"],
  assisted_levels: [{ ...ASSISTED_STAIR_ROOF, value_m: 26.2, axes: "1-2" }, { ...ASSISTED_STAIR_ROOF, axes: "9-10" }],
}] }), [
  "柱 KZ-1 · 标高 22.450-楼梯屋面 · 柱表在 12/33",
  "  上端「楼梯屋面」 26.200 · 建筑标高 · 模型辅助提案，不是图纸事实 · 1-2 轴",
  "柱 KZ-2 · 标高 22.450-楼梯屋面 · 柱表在 12/33",
  "  上端「楼梯屋面」按轴范围分别为 1-2 轴 26.200 建筑标高、9-10 轴 31.600 建筑标高 · 模型辅助提案，不是图纸事实",
]);
// On a column card an end its schedule row gives is the row's, set beside the card's own end; a kind the
// proposal did not state is said to be unstated; disagreeing sources are named.
assert.deepEqual(formatExtractLines("extract.column_extractor", { result_kind: "instances", items: [{
  fact_ref: "ground.column-instance:77@1", drawing: "11/33", mark: "KZ-28", grid: "9/B", section_mm: "500x500",
  elevation: "楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m)", schedule: "agree", schedule_rows: "13/33:50C93",
  assisted_levels: [{
    ...ASSISTED_STAIR_ROOF, via: "schedule_row", schedule_row: "13/33:50C93", row_elevation: "28.250-楼梯屋面", card_end_m: 31.6,
  }],
}, {
  fact_ref: "ground.column-instance:79@1", drawing: "11/33", mark: "KZ-23", grid: "9/C", elevation: "22.450至楼电梯屋面(26.20)",
  assisted_levels: [{
    ...ASSISTED_STAIR_ROOF, via: "schedule_row", schedule_row: "13/33:50CA1", row_elevation: "22.450-楼梯屋面", card_end_m: 26.2,
  }],
}, {
  fact_ref: "ground.column-instance:78@1", drawing: "08/33", mark: "KZ-10", grid: "2/A", unresolved_levels: "基础顶面",
  assisted_levels: [
    { name: "基础顶面", end: "lower", value_m: -1.5, elevation_kind: "structural", zone: "1-2/A-A" },
    { name: "屋面", end: "upper", value_m: 22.45 },
  ],
}, {
  fact_ref: "ground.column-instance:80@1", drawing: "01/07", mark: "KZ-1", grid: "1/A", unresolved_levels: "基础顶面",
  assist_ambiguous: [{
    name: "基础顶面", end: "lower", schedule_row: "03/07:a1",
    proposals: ["03/07 柱表行 -1.500 结构标高", "本图图名 -1.450 结构标高"], assist_refs: ["a@1", "b@1"],
  }],
}] }), [
  "11/33 柱 KZ-28 · 截面 500×500 · 轴网 9/B · 标高段 楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m) · 柱表一致",
  "  所属柱表行（13/33 28.250-楼梯屋面）上端「楼梯屋面」 31.600 · 建筑标高 · 模型辅助提案，不是图纸事实 · 9-10 轴 · 与本卡标高段上端一致",
  "11/33 柱 KZ-23 · 轴网 9/C · 标高段 22.450至楼电梯屋面(26.20)",
  "  所属柱表行（13/33 22.450-楼梯屋面）上端「楼梯屋面」 31.600 · 建筑标高 · 模型辅助提案，不是图纸事实 · 9-10 轴"
    + " · 本卡标高段上端为 26.200，与柱表行这一段的上端不同",
  "08/33 柱 KZ-10 · 轴网 2/A",
  "  下端「基础顶面」 -1.500 · 结构标高 · 模型辅助提案，不是图纸事实 · 范围 1-2/A-A",
  "  上端「屋面」 22.450 · 性质未说明 · 模型辅助提案，不是图纸事实",
  "01/07 柱 KZ-1 · 轴网 1/A",
  "  下端「基础顶面」：模型辅助提案不一致（03/07 柱表行 -1.500 结构标高／本图图名 -1.450 结构标高），未采用",
]);
// While an assist job of the extractor's task runs the card says so once, without a countdown or the agent's warning.
const ASSIST_RUNNING_WARNING = "模型判读正在后台进行（1 个由本项目的另一进程在判读）；本页只叠加了已存的结果，"
  + "不必等待，也不必为此再调模型辅助判读，之后再查本工具即可看到新结果。";
const runningRows = wireEnvelope("extract_column_extractor", {
  result_kind: "schedule_rows",
  items: [{ fact_ref: "ground.schedule-row:6aaf@1", drawing: "13/33", mark: "KZ-28", elevation: "28.250-楼梯屋面" }],
  assist: { status: "running", used_for: [], proposal_refs: [], job: { state: "running", reason: "running_elsewhere" } },
}, { warnings: [ASSIST_RUNNING_WARNING, "mark_alias_conflict：平面柱号 LZ-36 与柱表 11/33 大样 5A9F0 的 KZ-36 不一致。"] });
const runningRowsOut = formatEnvelopeOut(runningRows);
assert.deepEqual(runningRowsOut.split("\n").filter((line) => line.startsWith("模型")), ["模型辅助判读进行中"]);
assert.match(runningRowsOut, /13\/33 柱表 KZ-28/);
assert.match(runningRowsOut, /平面柱号 LZ-36/);
assert.doesNotMatch(runningRowsOut, /后台进行|assist\.resolve|data\.assist|秒|running/);
const RUNNING_JOB = { job_id: "job-1", state: "running", done: 1, total: 3, eta_s: 60 };
const runningSlabOut = formatEnvelopeOut(wireEnvelope("extract_slab_extractor", {
  result_kind: "fields", items: [], recovery_hint: "这张图没有板说明。", assist: { status: "running", job: RUNNING_JOB },
}, { status: "empty" }));
assert.deepEqual(runningSlabOut.split("\n").slice(-2), ["模型辅助判读进行中", "这张图没有板说明。"]);
assert.doesNotMatch(runningSlabOut, /60|1\/3/);
// An item shape the card does not know still shows its JSON beside the running line.
const runningOddOut = formatEnvelopeOut(wireEnvelope("extract_column_extractor", {
  result_kind: "odd", items: [{ fact_ref: "ground.column-odd:1@1" }], assist: { status: "running", job: RUNNING_JOB },
}));
assert.match(runningOddOut, /^模型辅助判读进行中$/m);
assert.match(runningOddOut, /ground\.column-odd:1@1/);
for (const status of ["applied", "not_run", "not_applicable", "disabled"]) {
  const out = formatEnvelopeOut(wireEnvelope("extract_column_extractor", {
    result_kind: "schedule_rows", items: [], recovery_hint: "没有柱表行。", assist: { status },
  }, { warnings: [ASSIST_RUNNING_WARNING] }));
  assert.doesNotMatch(out, /模型辅助判读进行中/, status);
  assert.match(out, /模型判读正在后台进行/, status);
}
// A task the project has switched off: the card says so in the extractor's words and nothing else about assist.
const A2_OFF_WARNING = "本项目未开启板说明条款的模型辅助，这些条款保持未解析。";
const switchedOffOut = formatEnvelopeOut(wireEnvelope("extract_slab_extractor", {
  result_kind: "fields", items: [], recovery_hint: "这张图没有板说明。", assist: { status: "disabled", used_for: [], proposal_refs: [] },
}, { warnings: [A2_OFF_WARNING] }));
assert.match(switchedOffOut, new RegExp(`^${A2_OFF_WARNING}$`, "m"));
assert.doesNotMatch(switchedOffOut, /模型辅助判读进行中|assist\.resolve|disabled/);
// An empty extractor result says what to try instead; an unknown item shape keeps the JSON preview.
const emptySlab = wireEnvelope("extract_slab_extractor", {
  result_kind: "panels", items: [], recovery_hint: "这张图没有板区格；换 result_kind=fields 看板说明。",
}, { status: "empty" });
assert.equal(formatEnvelopeOut(emptySlab), "这张图没有板区格；换 result_kind=fields 看板说明。");
const refsOnly = wireEnvelope("extract_slab_extractor", { result_kind: "fact_refs", items: [{ fact_ref: "ground.other:1@1" }] });
assert.match(formatEnvelopeOut(refsOnly), /"result_kind": "fact_refs"/);

// assist.resolve: the card says the job's state in Chinese, never a task id, a ref or an English status word.
const NO_ASSIST_INTERNALS = /structure\.|proposal|subject|cad:|workspace|ground\.|job-|running|completed|accepted|abstained|elsewhere|[a-z]+_[a-z]+/;
const ASSIST_SUMMARY = "标高名称归并：模型判读正在后台进行。";
function assistEnvelope(assist, extra = {}, data = {}) {
  return wireEnvelope("assist_resolve", { assist, ...data }, {
    status: "empty", summary: ASSIST_SUMMARY, counts: { total: 0, returned: 0, truncated: false }, ...extra,
  });
}
function runningAssist(job, poll) {
  return assistEnvelope({
    status: "running", task: "structure.level_alias", job, model_calls: 0, ...(poll === undefined ? {} : { poll_after_s: poll }),
  }, {}, { recovery_hint: "模型判读正在后台进行；稍后用同样的参数再调取回结果，期间可以先做别的。" });
}
assert.equal(toolTitle("assist_resolve"), "模型辅助判读");
assert.equal(canonicalCapabilityId("assist_resolve"), "assist.resolve");

const polled = runningAssist({ job_id: "job-1a2b", state: "running", done: 0, total: 1, eta_s: 115 }, 115);
assert.equal(resolveCardSummary(polled, "fallback"), "标高名称归并 · 后台判读中（模型请求 0/1） · 约 115 秒后可再取");
assert.equal(formatEnvelopeOut(polled), "标高名称归并 · 后台判读中（模型请求 0/1） · 约 115 秒后可再取");
assert.equal(statusChipLabel(polled.rawStatus, polled), "判读中", "a running job is not 无结果");
// Once the session may wait no more the result stops asking for the call: no countdown then.
const unpolled = runningAssist({ job_id: "job-1a2b", state: "running", done: 0, total: 1, eta_s: 60 });
assert.equal(resolveCardSummary(unpolled, "fallback"), "标高名称归并 · 后台判读中（模型请求 0/1） · 结果会出现在下一次提取器调用里");
assert.doesNotMatch(formatEnvelopeOut(unpolled), /秒/);
assert.equal(
  resolveCardSummary(runningAssist({ state: "running", reason: "running_elsewhere" }, 60), "fallback"),
  "标高名称归并 · 另一进程正在判读 · 约 60 秒后可再取",
);
assert.equal(
  resolveCardSummary(runningAssist({ jobs: 3, state: "running", done: 1, total: 4, running_elsewhere: 1, eta_s: 100 }), "fallback"),
  "标高名称归并 · 3 个判读任务在后台进行（模型请求 1/4），其中 1 个另一进程正在判读 · 结果会出现在下一次提取器调用里",
);
for (const envelope of [polled, unpolled]) assert.doesNotMatch(formatEnvelopeOut(envelope), NO_ASSIST_INTERNALS);

// One sentence per reason the job could not run; the chip names the state.
for (const [assist, line, chip] of [
  [{ status: "budget_exhausted", reason: "project_budget" }, "这版图纸的模型辅助额度已用完，图纸重新入库后恢复", "额度用完"],
  [{ status: "budget_exhausted", reason: "session_quota" }, "本次对话的模型辅助额度已用完", "额度用完"],
  [{ status: "unavailable", reason: "provider_error" }, "模型服务暂不可用，本次没有判读结果", "不可用"],
  [{ status: "timeout", reason: "drawings_changed" }, "图纸已重新入库，按旧图纸进行的判读已停止", "超时"],
  [{ status: "disabled", reason: "task_disabled" }, "模型辅助未开启，本次没有调用模型", "未开启"],
  [{ status: "completed", reason: "answered_before" }, "之前已判读过，没有可采纳的提案", "无结果"],
  [{ status: "unavailable", reason: "assist_not_wired" }, "本项目没有接入模型辅助，本次没有调用模型", "不可用"],
]) {
  const envelope = assistEnvelope({ task: "structure.level_alias", model_calls: 0, ...assist });
  assert.equal(resolveCardSummary(envelope, "fallback"), `标高名称归并 · ${line}`, assist.reason);
  assert.equal(statusChipLabel(envelope.rawStatus, envelope), chip, assist.reason);
  assert.doesNotMatch(formatEnvelopeOut(envelope), NO_ASSIST_INTERNALS);
}
assert.equal(resolveCardSummary(assistEnvelope({ status: "completed", reason: "nothing_to_ask", model_calls: 0 }), "fallback"), "没有需要模型判读的内容");

// Completed: how many proposals, then each one's gist, without refs, handles or the task id.
const proposals = [
  {
    proposal_ref: "workspace.assist-proposal:9f2c@1", task: "structure.level_alias", subject_ref: "cad:84194:5E7B3",
    provenance: "llm_assisted_unverified", drawing_id: "84194", flags: ["architectural_elevation"],
    answer: {
      unit: "column_row", drawing_id: "84194", formal_number: "08/33", handles: ["5E7B3"], name: "顶层", name_key: "顶层",
      level_id: "L07", value_m: 22.45, value_text: "22.450", mark: "KZ-1", axis_from: "C", axis_to: "D", binding_scope: "C-D轴",
    },
    evidence: [{ ref: "cad:84194:5E7B3", text: "顶层" }],
  },
  {
    proposal_ref: "workspace.assist-proposal:77aa@1", task: "structure.level_alias", subject_ref: "cad:84194:5E7C0",
    answer: { formal_number: "08/33", name: "屋面", mark: "KZ-36", candidates: ["L09", "L10"], values_m: [7.75, 8.95], note: "柱位分属两个绑定的轴范围" },
  },
  {
    proposal_ref: "workspace.assist-proposal:1b3d@1", task: "structure.slab_note_clause", subject_ref: "cad:84207:2A11",
    flags: ["scope_unlocated"],
    answer: {
      formal_number: "16/33", quantity: "thickness_mm", value_text: "150", scope_kind: "axis_range", scope_texts: ["C-D轴"],
      axis_range: { labels: ["C", "D"], orientation: "horizontal" }, clause_text: "C-D轴间板厚150", applies: true,
    },
  },
];
const completed = wireEnvelope("assist_resolve", {
  assist: {
    status: "completed", task: ["structure.level_alias", "structure.slab_note_clause"], model: "deepseek-v4-pro",
    counts: { requested: 4, accepted: 2, abstained: 1, dropped: 1, not_attempted: 0, unverifiable: 0 },
    dropped_reasons: { value_not_verbatim: 1 }, cache: { hits: 0, misses: 1 }, call_refs: ["assist-call:1"], model_calls: 1,
  },
  runs: [{ task: "structure.level_alias", status: "completed", counts: { accepted: 2 }, model_calls: 1, proposals: 2 }],
  proposals,
}, {
  summary: "标高名称归并、板说明条款拆解：3 条模型提案已逐字核对并存入工作区（不是图纸事实）。",
  counts: { total: 3, returned: 3, truncated: false },
  warnings: ["1 条提案的主体不属于本任务这一侧（方案/图纸），未存储。"],
});
const completedOut = formatEnvelopeOut(completed);
assert.deepEqual(completedOut.split("\n"), [
  "标高名称归并、板说明条款拆解 · 3 条提案已逐字核对（不是图纸事实）",
  "判读 4 项 · 采纳 2 · 弃权 1 · 未通过核对 1",
  "本次请求模型 1 次",
  "08/33 · KZ-1「顶层」 · 标高 22.450 · 范围 C-D轴 · 建筑标高",
  "08/33 · KZ-36「屋面」 · 未取定，候选 7.750、8.950 · 柱位分属两个绑定的轴范围",
  "16/33 · 板厚 150 · 范围 C–D 轴 · 「C-D轴间板厚150」 · 范围未在本图标出",
  "1 条提案的主体不属于本任务这一侧（方案/图纸），未存储。",
]);
assert.doesNotMatch(completedOut, NO_ASSIST_INTERNALS);
assert.equal(resolveCardSummary(completed, "fallback"), "标高名称归并、板说明条款拆解 · 3 条提案已逐字核对（不是图纸事实）");
assert.equal(statusChipLabel(completed.rawStatus, completed), "完成");

// Read back from the store; the rest of a truncated answer is in the workspace, said once.
const stored = wireEnvelope("assist_resolve", {
  assist: { status: "completed", task: "structure.level_alias", reason: "answered_before", model_calls: 0 },
  proposals: proposals.slice(0, 1),
  pending: { count: 2, drawing_ids: ["84195", "84196"], reason: "max_calls" },
}, {
  status: "truncated",
  counts: { total: 4, returned: 1, truncated: true },
  warnings: [
    "本次 4 条提案只返回前 1 条，全部已存入工作区；提取器会经叠加层读到全部已存提案，不必为此再调本工具。",
    "还有 2 张图本次未处理：本次调用可发的模型请求已用完；继续使用确定性结果，不要重试。",
  ],
});
assert.deepEqual(formatEnvelopeOut(stored).split("\n"), [
  "标高名称归并 · 1 条提案已逐字核对（不是图纸事实）",
  "读取已存结果，未再请求模型",
  "08/33 · KZ-1「顶层」 · 标高 22.450 · 范围 C-D轴 · 建筑标高",
  "还有 2 张图待处理",
  "共 4 条提案，只列出前 1 条，其余已存入工作区",
]);
// The warnings say without a code what the card's own lines say (running, drawings left, truncated): shown once.
const RUNNING_HINTS = [
  "模型判读正在后台进行（1 个任务，模型请求 0/1，预计还需约 115 秒，建议约 115 秒后再取）；稍后用同样的参数再调取回结果，期间可以先做别的。",
  "模型判读仍在后台进行（1 个由本项目的另一进程在判读），本会话的等待额度已用完：结果会出现在下一次提取器调用的叠加里，"
    + "不要再调本工具；先按确定性结果继续，并说明模型辅助尚未完成。",
];
const coveredOut = formatEnvelopeOut(wireEnvelope("assist_resolve", {
  assist: { status: "running", task: "structure.level_alias", job: { state: "running", reason: "running_elsewhere" }, model_calls: 0 },
  proposals: proposals.slice(0, 1),
  pending: { count: 2, drawing_ids: ["84195", "84196"], reason: "max_calls" },
}, {
  status: "truncated",
  counts: { total: 4, returned: 1, truncated: true },
  warnings: [...RUNNING_HINTS, ...stored.warnings, "部分辅助任务模块未能加载。"],
}));
assert.deepEqual(coveredOut.split("\n"), [
  "标高名称归并 · 另一进程正在判读 · 结果会出现在下一次提取器调用里",
  "已核对的提案 1 条（不是图纸事实）",
  "读取已存结果，未再请求模型",
  "08/33 · KZ-1「顶层」 · 标高 22.450 · 范围 C-D轴 · 建筑标高",
  "还有 2 张图待处理",
  "共 4 条提案，只列出前 1 条，其余已存入工作区",
  "部分辅助任务模块未能加载。",
]);
assert.doesNotMatch(coveredOut, /后台进行|本次未处理|只返回前|秒/);
assert.equal(statusChipLabel(stored.rawStatus, stored), "还有更多");
// A scope given as bare axis labels reads as axes; one already worded stays as written.
const bareScope = wireEnvelope("assist_resolve", {
  assist: { status: "completed", task: "structure.level_alias", reason: "answered_before", model_calls: 0 },
  proposals: [
    { task: "structure.level_alias", answer: { formal_number: "11/33", mark: "KZ-34", name: "楼梯屋面", value_text: "31.600", binding_scope: "9-10" } },
    { task: "structure.level_alias", answer: { formal_number: "29/33", name: "屋面", value_text: "28.250", binding_scope: "9-10/A-G" } },
    { task: "structure.level_alias", answer: { formal_number: "28/33", name: "屋面", value_text: "22.500", binding_scope: "主楼部分" } },
  ],
});
assert.deepEqual(formatEnvelopeOut(bareScope).split("\n").slice(2), [
  "11/33 · KZ-34「楼梯屋面」 · 标高 31.600 · 范围 9-10 轴",
  "29/33 · 「屋面」 · 标高 28.250 · 范围 9-10/A-G 轴",
  "28/33 · 「屋面」 · 标高 22.500 · 范围 主楼部分",
]);

// Candidates asked by fact_refs: a tally of what became of them.
const subjects = assistEnvelope({ status: "completed", task: "drawing.candidate_resolve", model_calls: 1 }, {}, {
  subjects: [
    { fact_ref: "ground.drawing-candidate:01@1", state: "proposed" },
    { fact_ref: "ground.drawing-candidate:02@1", state: "abstained" },
    { fact_ref: "ground.drawing-candidate:03@1", state: "not_found" },
    { fact_ref: "ground.drawing-candidate:04@1", state: "brand_new_state" },
  ],
});
assert.deepEqual(formatEnvelopeOut(subjects).split("\n"), [
  "模型没有给出能通过核对的结论",
  "候选 4 个：已给提案 1 · 模型弃权 1 · 不在图纸事实中 1 · 其他 1",
  "本次请求模型 1 次",
]);

// A refused call reads as its error; the arguments name the task in Chinese while the call runs.
const repeatedAssist = wireEnvelope("assist_resolve", null, {
  ok: false, status: "error", summary: "assist.resolve：重复调用。",
  error: { code: "repeated_identical_call", recovery_hint: "结果已在上下文，请引用已有 toolresult，换参数或换工具。" },
});
assert.equal(resolveCardSummary(repeatedAssist, "fallback"), "重复的相同调用 · 结果已在上下文，请引用已有 toolresult，换参数或换工具。");
assert.equal(statusChipLabel(repeatedAssist.rawStatus, repeatedAssist), "出错");
assert.equal(summarizeToolArgs("assist_resolve", JSON.stringify({ task: "structure.level_alias" })), "标高名称归并");
assert.equal(summarizeToolArgs("assist_resolve", JSON.stringify({ task: "structure.slab_note_clause", drawing_id: "16/33" })), "板说明条款拆解 · 图纸 16/33");
assert.equal(summarizeToolArgs("assist_resolve", JSON.stringify({ fact_refs: ["ground.drawing-candidate:01@1", "ground.drawing-candidate:02@1"] })), "2 个候选");
assert.equal(summarizeToolArgs("assist_resolve", JSON.stringify({ task: "drawing.brand_new" })), "辅助任务");


