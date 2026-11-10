import assert from "node:assert/strict";
import {
  formatEnvelopeOut,
  formatPlanHitLines,
  formatSelectionHitLines,
  parseToolEnvelope,
  resolveCardSummary,
  resolveToolCardState,
  PLAN_EMPTY_COPY,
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


