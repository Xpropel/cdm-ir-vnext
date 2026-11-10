import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  canonicalCapabilityId,
  emptyCopyFor,
  formatEnvelopeOut,
  formatPlanHitLines,
  formatReviewLines,
  formatSelectionHitLines,
  parseToolEnvelope,
  resolveCardSummary,
  resolveToolCardState,
  sheetNumbersFromEnvelope,
  summarizeToolArgs,
  toolTitle,
  toolWireName,
  PLAN_EMPTY_COPY,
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
assert.match(searchLines[0], /KL1/);
assert.match(searchLines[0], /section_mm/);
assert.match(searchLines[0], /2\.1/);
assert.match(searchLines[0], /截面 300×700/);
assert.doesNotMatch(searchLines[0], /fact_ref/);
assert.doesNotMatch(searchLines[0], /ground\.plan-param/);

const emptyQuote = formatPlanHitLines("plan.search", {
  hits: [{ member_id_norm: "KL9", param_type: "section_mm", quote: "", section_path: "9.9" }],
});
assert.equal(emptyQuote[0], "KL9 section_mm：方案未写该内容");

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
assert.match(resolveCardSummary(searchParsed, "fallback"), /KL1 section_mm/);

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
assert.match(checkLines[0], /KL1 concrete_grade/);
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
assert.match(resolveCardSummary(wireSearch, "fallback"), /KL1 section_mm/);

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
      resolved_handles: ["6B8DC"],
      unresolved_handles: [],
    },
    {
      finding_id: "rf-2",
      title: "后浇带位置与图纸不符",
      severity: "critical",
      drawing_ids: ["6D8D4", "7A1"],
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
assert.ok(recordOut.includes("[高] 方案未写明 BPB01 筏板厚度 600mm · 6D8D4"));
assert.ok(recordOut.includes("[严重] 后浇带位置与图纸不符 · 6D8D4、7A1 · 1 个引用未定位"));
assert.ok(recordOut.includes("[低] 柱表与平面柱编号核对 · 57C41 · 3 个引用未定位"));
assert.ok(recordOut.includes("第 4 条未记录：方案原文未找到"));
assert.ok(recordOut.includes("第 5 条未记录：与本次调用中的另一条重复"));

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
assert.ok(revealOut.includes("跳过 rf-9：图纸证据无法定位"));
assert.ok(revealOut.includes("跳过 rf-10：问题库中没有这条问题"));
assert.ok(revealOut.includes("跳过 rf-11：问题已撤回"));
assert.ok(revealOut.includes("跳过 rf-12：这张图上没有它的证据"));
assert.doesNotMatch(formatEnvelopeOut(revealed), /focus_bbox|boxes/);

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


