// WP1-1: plan image transcripts on the cards. A transcript is a model's reading of a
// picture: every line that shows one says 图片转写·待核对, and no card says it was checked.
import assert from "node:assert/strict";
import {
  canonicalCapabilityId,
  formatEnvelopeOut,
  formatPlanHitLines,
  parseToolEnvelope,
  resolveCardSummary,
  statusChipLabel,
  summarizeToolArgs,
  toolTitle,
  warningText,
  FIGURE_TEXT_LABEL,
  IMAGE_TRANSCRIPT_LABEL,
  PLAN_FIGURES_UNCHECKED_COPY,
  PLAN_IMAGES_UNCHECKED_COPY,
  PLAN_TRANSCRIBED_EMPTY_COPY,
} from "./envelopeView.ts";

const NEVER_CHECKED = /已核对|校验通过|核对通过/;

function wireEnvelope(capabilityId, data, extra = {}) {
  const row = { ok: true, status: "ok", capability_id: capabilityId, summary: "完成。", data, ...extra };
  return parseToolEnvelope([row.summary, JSON.stringify(row, null, 2)].join("\n"));
}

const TABLE = {
  origin: "llm_transcription",
  status: "proposed",
  label: IMAGE_TRANSCRIPT_LABEL,
  image_kind: "table",
  rows: [
    ["结构类别", "", "强度等级", "", "抗渗等级"],
    ["地下构件", "垫层", "C15", "", "±0.0以下P8仅用于电梯基坑处"],
    ["", "基础", "C35", "", ""],
  ],
  free_text: ["所有拌制混凝土的水泥,粗细骨料,水及其他的外加剂,必须进行严格的验收."],
  illegible: false,
  uncertain: ["r3c4"],
  proposal_ref: "assist:plan.image_transcribe:sha256:26f4@1",
};

function picture(extra = {}) {
  return {
    kind: "image", image_id: "img:26f41401071d215d", ordinal: 3, section_path: "1.3", section: "1.3工程概况",
    paragraph_id: "p12", media_type: "image/png", width: 870, height: 725, ...extra,
  };
}

assert.equal(IMAGE_TRANSCRIPT_LABEL, "图片转写·待核对");
assert.equal(toolTitle("plan_read_images"), "方案图片转写");
assert.equal(canonicalCapabilityId("plan_read_images"), "plan.read_images");
assert.equal(
  summarizeToolArgs("plan_read_images", JSON.stringify({ inbox_entry_id: "inbox:reference:a", image_ids: ["img:26f41401071d215d", "img:13632cb11b62168c"] })),
  "2 张图片",
);
// Older sessions carry the code; the backend now sends the sentence, shown as it is.
assert.equal(warningText("contains_image_transcripts"), "含模型的图片转写（图片转写·待核对），不是方案原文");
const TRANSCRIPTS_WARNING = "含模型读图的转写（图片转写·待核对），不是方案原文，未经核对。";
assert.equal(warningText(TRANSCRIPTS_WARNING), TRANSCRIPTS_WARNING);

// plan.read_images: the backend summary heads the card; each picture its place, then its rows, labelled;
// ※ marks the cells and lines in uncertain.
const read = wireEnvelope("plan_read_images", {
  inbox_entry_id: "inbox:reference:a",
  images: [
    picture({ transcript: TABLE }),
    picture({ image_id: "img:01369a8c350bb09c", ordinal: 1, section_path: "", section: "", transcript: null,
      transcript_status: "skipped_decorative" }),
  ],
  assist: { status: "completed", task: "plan.image_transcribe", label: IMAGE_TRANSCRIPT_LABEL, requested: 2, transcribed: 1, model_calls: 1 },
}, {
  summary: "方案图片转写：1 张图片附模型转写（图片转写·待核对：模型读图结果，不是方案原文，未经核对）；1 张是装饰性或格式不支持的图片，不转写。",
  warnings: [TRANSCRIPTS_WARNING],
});
assert.ok(read);
assert.deepEqual(formatEnvelopeOut(read).split("\n"), [
  "1.3工程概况 · 图 3 · 表格 · 图片转写·待核对",
  "  ※ 为看不清或两遍读得不一样的格或条（1 处），需人工核对",
  "  结构类别 |  | 强度等级 |  | 抗渗等级",
  "  地下构件 | 垫层 | C15 |  | ±0.0以下P8仅用于电梯基坑处",
  "   | 基础 | C35 | ※ | ",
  "  所有拌制混凝土的水泥,粗细骨料,水及其他的外加剂,必须进行严格的验收.",
  "方案开头 · 图 1 · 装饰性图片，不转写",
  "本次请求模型 1 次",
  TRANSCRIPTS_WARNING,
]);
const doubted = wireEnvelope("plan_read_images", {
  images: [picture({ transcript: { ...TABLE, uncertain: ["r2c3", "t1"], read_check: { reads: 2, places: 9, agreed: 7, all_uncertain: false } } })],
  assist: { status: "completed", model_calls: 2 },
});
assert.deepEqual(formatEnvelopeOut(doubted).split("\n").slice(1, 6), [
  "  ※ 为看不清或两遍读得不一样的格或条（2 处），需人工核对",
  "  结构类别 |  | 强度等级 |  | 抗渗等级",
  "  地下构件 | 垫层 | ※C15 |  | ±0.0以下P8仅用于电梯基坑处",
  "   | 基础 | C35 |  | ",
  "  ※所有拌制混凝土的水泥,粗细骨料,水及其他的外加剂,必须进行严格的验收.",
]);
const unclear = wireEnvelope("plan_read_images", {
  images: [picture({ transcript: { ...TABLE, uncertain: ["r1c1", "r2c3"], read_check: { reads: 2, places: 9, agreed: 3, all_uncertain: true } } })],
  assist: { status: "completed", model_calls: 2 },
});
const unclearLines = formatEnvelopeOut(unclear).split("\n");
assert.equal(unclearLines[1], "  两遍读图出入大，整张按看不清对待，需人工核对");
assert.ok(!unclearLines.some((line) => line.includes("※")));
assert.match(resolveCardSummary(read, "fallback"), /^方案图片转写：1 张图片附模型转写（图片转写·待核对/);
assert.equal(statusChipLabel(read.rawStatus, read), "完成");
assert.doesNotMatch(formatEnvelopeOut(read), NEVER_CHECKED);

// A long transcript shows its first rows and how many there are.
const long = wireEnvelope("plan_read_images", {
  images: [picture({ transcript: { ...TABLE, rows: Array.from({ length: 10 }, (_, row) => [`第${row + 1}行`]), free_text: [] } })],
  assist: { status: "completed", model_calls: 0 },
});
const longLines = formatEnvelopeOut(long).split("\n");
assert.equal(longLines.length, 1 + 8 + 1);
assert.equal(longLines.at(-1), "  …共 10 行");

// Running: an empty envelope, so the chip says the job runs, not 无结果; the picture says so too.
const running = wireEnvelope("plan_read_images", {
  images: [picture({ transcript: null, transcript_status: "running", job: { job_id: "assist-job:1", state: "running", done: 0, total: 1 } })],
  assist: { status: "running", task: "plan.image_transcribe", requested: 1, transcribed: 0, model_calls: 0, poll_after_s: 90 },
  recovery_hint: "图片转写正在后台进行（1 张图片，预计还需约 90 秒，建议约 90 秒后再取）；稍后用同样的参数再调取回结果，期间可以先做别的。",
}, { status: "empty", summary: "方案图片转写：1 张正在后台转写。", counts: { total: 1, returned: 0, truncated: false } });
assert.equal(statusChipLabel(running.rawStatus, running), "转写中");
assert.equal(formatEnvelopeOut(running), "1.3工程概况 · 图 3 · 正在后台转写");
assert.equal(resolveCardSummary(running, "fallback"), "方案图片转写：1 张正在后台转写。");
for (const [status, chip] of [["disabled", "未开启"], ["budget_exhausted", "额度用完"], ["unavailable", "不可用"]]) {
  const envelope = wireEnvelope("plan_read_images", { images: [], assist: { status } }, { status: "empty" });
  assert.equal(statusChipLabel(envelope.rawStatus, envelope), chip, status);
}

// plan.read lists the stored transcripts after the text, labelled; pictures without one stay off the card.
const page = formatPlanHitLines("plan.read", {
  chunks: [{ section_path: "1.3", text: "1)混凝土结构各部位砼强度等级详见下表:" }],
  images: [picture({ transcript: TABLE }), picture({ image_id: "img:13632cb11b62168c", ordinal: 7, transcript: null, transcript_status: "not_run" })],
});
assert.equal(page[0], "1.3 「1)混凝土结构各部位砼强度等级详见下表:」");
assert.equal(page[1], "1.3工程概况 · 图 3 · 表格 · 图片转写·待核对");
assert.ok(!page.some((line) => line.includes("尚未转写")));
assert.equal(formatPlanHitLines("plan.read", { chunks: [{ section_path: "2", text: "正文" }], images: [picture({ transcript: null, transcript_status: "disabled" })] }).length, 1);

// plan.read lists the page's Word figures: their text-box text is plan text, the drawing is not read.
assert.deepEqual(formatPlanHitLines("plan.read", {
  chunks: [{ section_path: "3.3", text: "梁的竖直施工缝支模方法见下图:" }],
  figures: [
    { kind: "figure", figure_id: "fig:1", figure_kind: "shapes", section_path: "3.3", section: "3.3施工缝留置",
      label: FIGURE_TEXT_LABEL, texts: ["不小于梁高且不小于600mm", "铁丝网片"], drawing: "not_read" },
    { kind: "figure", figure_id: "fig:2", figure_kind: "chart", section_path: "3.3", section: "3.3施工缝留置",
      texts: [], text_status: "not_read", drawing: "not_read" },
  ],
}), [
  "3.3 「梁的竖直施工缝支模方法见下图:」",
  "3.3施工缝留置 · Word 图形 · 图形内文本框文字，图形未读",
  "  不小于梁高且不小于600mm",
  "  铁丝网片",
  "3.3施工缝留置 · Word 图表 · 文字和图形未读",
]);

// plan.search: a transcript hit says what it is; one on a place in doubt (uncertain) says so too.
assert.deepEqual(formatPlanHitLines("plan.search", {
  hits: [
    { match: "body", section_path: "3.1", quote: "基础筏板属大体积混凝土" },
    {
      match: "image_transcript", source: "image_transcript", label: IMAGE_TRANSCRIPT_LABEL, section_path: "1.3",
      quote: "地下构件 | 垫层 | C15 |  | ±0.0以下P8仅用于电梯基坑处", place: "r2", image_id: "img:26f41401071d215d",
    },
    {
      match: "image_transcript", source: "image_transcript", label: IMAGE_TRANSCRIPT_LABEL, section_path: "1.4",
      quote: "浆纱染色车间", place: "t8", uncertain: true, image_id: "img:13632cb11b62168c",
    },
    {
      match: "figure_text", label: FIGURE_TEXT_LABEL, section_path: "3.3", quote: "不小于梁高且不小于600mm",
      place: "t1", figure_id: "fig:1",
    },
  ],
}), [
  "3.1 「基础筏板属大体积混凝土」",
  "1.3 「地下构件 | 垫层 | C15 |  | ±0.0以下P8仅用于电梯基坑处」（图片转写·待核对）",
  "※ 1.4 「浆纱染色车间」（图片转写·待核对，看不清）",
  "3.3 「不小于梁高且不小于600mm」（图形内文本框文字）",
]);

// The plan list counts a plan's pictures with a transcript, labelled; "未转写" only where none has one.
const catalog = wireEnvelope("ui_catalog_documents", {
  plans: [
    { original_name: "混凝土工程施工方案.docx", intake_status: "ingested", image_count: 7, images_transcribed: false, transcribed_image_count: 6 },
    { original_name: "模板方案.docx", intake_status: "ingested", image_count: 3, images_transcribed: false, transcribed_image_count: 0 },
    { original_name: "脚手架方案.docx", intake_status: "ingested", image_count: 0, images_transcribed: false, transcribed_image_count: 0 },
  ],
  drawing_set: { sheet_count: 33 },
  counts: { plans: 3, ingested: 3 },
});
assert.deepEqual(formatEnvelopeOut(catalog).split("\n"), [
  "方案文件 3 份 · 已入库 3 份 · 图纸 33 张",
  "混凝土工程施工方案.docx · 已入库 · 7 张图片（6 张有转写，图片转写·待核对）",
  "模板方案.docx · 已入库 · 3 张图片未转写",
  "脚手架方案.docx · 已入库",
]);
assert.doesNotMatch(formatEnvelopeOut(catalog), NEVER_CHECKED);

// An empty search: "neither text nor transcripts" only when every picture was transcribed.
function emptySearch(coverage) {
  return parseToolEnvelope(JSON.stringify({
    status: "empty", summary: "施工方案侧：没有。", capability_id: "plan.search",
    data: { hits: [], items: [], match_counts: { param: 0, body: 0, image_transcript: 0 }, reading_coverage: coverage },
    counts: { returned: 0, total: 0 },
  }));
}
const searched = { body_text: "searched", documents: 1, paragraphs: 120, embedded_media_count: 6 };
assert.equal(resolveCardSummary(emptySearch({ ...searched, embedded_images: "transcribed_by_model" })), PLAN_TRANSCRIBED_EMPTY_COPY);
assert.equal(resolveCardSummary(emptySearch({ ...searched, embedded_images: "partially_transcribed" })), PLAN_IMAGES_UNCHECKED_COPY);
assert.equal(resolveCardSummary(emptySearch({ ...searched, embedded_images: "not_transcribed" })), PLAN_IMAGES_UNCHECKED_COPY);
assert.doesNotMatch(PLAN_TRANSCRIBED_EMPTY_COPY, NEVER_CHECKED);
// Every picture transcribed but a Word figure left: never "都没有".
const figures = { body: 1, text_read: 1 };
assert.equal(
  resolveCardSummary(emptySearch({ ...searched, embedded_media_count: 0, embedded_images: "partially_transcribed", figure_counts: figures })),
  PLAN_FIGURES_UNCHECKED_COPY,
);
assert.equal(
  resolveCardSummary(emptySearch({ ...searched, embedded_images: "transcribed_by_model", figure_counts: figures })),
  PLAN_FIGURES_UNCHECKED_COPY,
);

console.log("planImages.test.mjs passed");
