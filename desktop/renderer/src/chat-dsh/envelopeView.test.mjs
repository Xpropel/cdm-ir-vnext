import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  canonicalCapabilityId,
  emptyCopyFor,
  errorCodeLabel,
  formatEnvelopeOut,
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
  rejected: [{ index: 3, reason: "quote_not_found" }, { index: 4, reason: "duplicate_in_call" }],
  withdrawn: [],
  open_count: 5,
});
assert.ok(recorded);
const recordOut = formatEnvelopeOut(recorded).split("\n");
assert.equal(resolveCardSummary(recorded, "fallback"), "记录 3 条 · 拒绝 2 条 · 严重 1 · 高 1 · 低 1 · 未关闭共 5 条");
assert.ok(recordOut.includes("[高] 方案未写明 BPB01 筏板厚度 600mm · 06/33"));
assert.ok(recordOut.includes("[严重] 后浇带位置与图纸不符 · 06/33、7A1 · 1 个引用未定位"), "a sheet without a number keeps its id");
assert.ok(recordOut.includes("[低] 柱表与平面柱编号核对 · 57C41 · 3 个引用未定位"));
assert.ok(recordOut.includes("第 4 条未记录：方案原文未找到"));
assert.ok(recordOut.includes("第 5 条未记录：与本次调用中的另一条重复"));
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


