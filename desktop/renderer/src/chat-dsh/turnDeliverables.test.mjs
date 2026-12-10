import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context);
    } catch {
      return nextResolve(`${specifier}.ts`, context);
    }
  },
});

const { collectTurnDeliverables, stripInternalArtifactPaths } = await import("./turnDeliverables.ts");

function makeItems() {
  return [
    { kind: "user", key: "u1", turnId: "turn-1", text: "审查1.3节" },
    {
      kind: "tool",
      key: "t1",
      turnId: "turn-1",
      callId: "c1",
      toolName: "review_findings_record",
      argsRaw: "{}",
      state: "ok",
      output: JSON.stringify({
        ok: true,
        capability_id: "review.findings.record",
        data: {
          recorded: [
            { finding_id: "rf-1", drawing_ids: ["84944"], drawing_numbers: { "84944": "01/33" } },
            { finding_id: "rf-2", drawing_ids: ["6D8D4"], drawing_numbers: { "6D8D4": "06/33" } },
            { finding_id: "rf-3", drawing_ids: ["6D8D4"], drawing_numbers: { "6D8D4": "06/33" } },
          ],
        },
      }),
    },
    {
      kind: "tool",
      key: "t2",
      turnId: "turn-1",
      callId: "c2",
      toolName: "ui_reveal_findings",
      argsRaw: JSON.stringify({ drawing_id: "84944" }),
      state: "ok",
      output: JSON.stringify({
        ok: true,
        capability_id: "ui.reveal_findings",
        data: {
          drawing_id: "84944",
          drawing_number: "01/33",
          drawing_title: "结构施工图设计总说明",
          revealed: [{ finding_id: "rf-1", label: "强度不符", severity: "critical", box_count: 1 }],
        },
      }),
    },
    {
      kind: "tool",
      key: "t3",
      turnId: "turn-1",
      callId: "c3",
      toolName: "plan_annotate_review",
      argsRaw: "{}",
      state: "ok",
      output: JSON.stringify({
        ok: true,
        capability_id: "plan.annotate_review",
        data: {
          stored_name: "混凝土工程施工方案（模型审查批注版-abcd1234）.docx",
          annotation_count: 8,
        },
      }),
    },
    {
      kind: "assistant",
      key: "a1",
      turnId: "turn-1",
      blocks: [{ kind: "text", text: "审查完成，共发现 3 处关键问题。" }],
      streaming: false,
      interrupted: false,
    },
  ];
}

test("hides deliverables while the active turn is still running or streaming", () => {
  const items = makeItems();
  const whileRunning = collectTurnDeliverables(items, true);
  assert.equal(whileRunning.byTurnId.size, 0);

  const streamingItems = items.map((item) =>
    item.kind === "assistant" ? { ...item, streaming: true } : item,
  );
  const whileStreaming = collectTurnDeliverables(streamingItems, false);
  assert.equal(whileStreaming.byTurnId.size, 0);
});

test("attaches revealed sheets, recorded sheets, and annotated docx strictly at turn end", () => {
  const items = makeItems();
  const { byTurnId, lastIndexByTurnId } = collectTurnDeliverables(items, false);
  assert.equal(lastIndexByTurnId.get("turn-1"), items.length - 1);

  const turn = byTurnId.get("turn-1");
  assert.ok(turn);
  assert.equal(turn.sheets.length, 2);
  // Revealed sheet comes first
  assert.equal(turn.sheets[0].drawingId, "84944");
  assert.equal(turn.sheets[0].drawingNumber, "01/33");
  assert.equal(turn.sheets[0].revealed, true);
  assert.equal(turn.sheets[0].findingCount, 1);
  // Other recorded sheet follows
  assert.equal(turn.sheets[1].drawingId, "6D8D4");
  assert.equal(turn.sheets[1].drawingNumber, "06/33");
  assert.equal(turn.sheets[1].revealed, false);
  assert.equal(turn.sheets[1].findingCount, 2);

  assert.equal(turn.docs.length, 1);
  assert.equal(turn.docs[0].annotationCount, 8);
  assert.equal(turn.docs[0].title, "混凝土工程施工方案（模型审查批注版-abcd1234）");
});

test("keeps earlier completed turn deliverables visible while a newer turn runs", () => {
  const items = [
    ...makeItems(),
    { kind: "user", key: "u2", turnId: "turn-2", text: "再查一下后浇带" },
    {
      kind: "tool",
      key: "t4",
      turnId: "turn-2",
      callId: "c4",
      toolName: "ui_show_sheet",
      argsRaw: JSON.stringify({ drawing_id: "240BF" }),
      state: "ok",
      output: JSON.stringify({
        ok: true,
        capability_id: "ui.show_sheet",
        data: { drawing_id: "240BF", drawing_number: "23/33" },
      }),
    },
  ];
  const { byTurnId } = collectTurnDeliverables(items, true);
  assert.ok(byTurnId.has("turn-1"), "completed turn-1 should remain visible");
  assert.ok(!byTurnId.has("turn-2"), "in-progress turn-2 should stay hidden until finished");
});

test("strips internal plan-annotations file paths from assistant closing prose", () => {
  const sample =
    "Word 批注版已生成，8 条批注全部锚定到 1.3 节正文引句“1)混凝土结构各部位砼强度等级详见下表:”，未定位 0 条：`plan-annotations/混凝土工程施工方案（模型审查批注版-29ca3779）.docx`（`混凝土工程施工方案（模型审查批注版-29ca3779）.docx`）。";
  assert.equal(
    stripInternalArtifactPaths(sample),
    "Word 批注版已生成，8 条批注全部锚定到 1.3 节正文引句“1)混凝土结构各部位砼强度等级详见下表:”，未定位 0 条。",
  );

  const sample2 =
    "已生成批注版（`plan-annotations/demo.docx`），详见下方卡片。";
  assert.equal(stripInternalArtifactPaths(sample2), "已生成批注版，详见下方卡片。");

  const sample3 =
    "**Word 批注版**：8 条批注全部精确锚定到方案原文引句，未定位 0 条：`混凝土工程施工方案（模型审查批注版-74d8df7f）.docx`。";
  assert.equal(
    stripInternalArtifactPaths(sample3),
    "**Word 批注版**：8 条批注全部精确锚定到方案原文引句，未定位 0 条。",
  );
});

test("stripInternalArtifactPaths stays strictly linear on long Chinese prose with colons and parens", () => {
  const longProse =
    "对照05/33、06/33、19/33、23/33、27/33结构图纸核查发现：" +
    "方案1.3节与3.1.2节基础筏板混凝土强度等级与抗渗等级及大体积混凝土定性均与图纸不一致".repeat(6) +
    "（含水池处600mm筏板BPB01与主楼独立基础DJP01/05/06选型冲突及三层800mm后浇带遗漏问题）" +
    "：" +
    "方案原文未区分主楼独立基础与水池局部筏板导致条形基础表述与实际施工图严重脱节".repeat(4) +
    "；Word 批注版已生成：`plan-annotations/混凝土工程施工方案（模型审查批注版-29ca3779）.docx`（`混凝土工程施工方案（模型审查批注版-29ca3779）.docx`）。";
  const t0 = performance.now();
  const cleaned = stripInternalArtifactPaths(longProse);
  const elapsedMs = performance.now() - t0;
  assert.ok(elapsedMs < 25, `expected linear <25ms, got ${elapsedMs.toFixed(2)}ms`);
  assert.ok(!cleaned.includes("plan-annotations/"));
  assert.ok(!cleaned.includes(".docx"));
  assert.ok(cleaned.includes("基础筏板混凝土强度等级"));
});

test("keeps only the final revised annotated docx per source plan within one turn", () => {
  const items = [
    { kind: "user", key: "u1", turnId: "turn-1", text: "审查方案" },
    {
      kind: "tool",
      key: "t1",
      turnId: "turn-1",
      callId: "c1",
      toolName: "plan_annotate_review",
      argsRaw: "{}",
      state: "ok",
      output: JSON.stringify({
        ok: true,
        capability_id: "plan.annotate_review",
        data: {
          inbox_entry_id: "inbox:reference:planA",
          stored_name: "混凝土工程施工方案（模型审查批注版-95c517c1）.docx",
          annotation_count: 12,
        },
      }),
    },
    {
      kind: "tool",
      key: "t2",
      turnId: "turn-1",
      callId: "c2",
      toolName: "plan_annotate_review",
      argsRaw: "{}",
      state: "ok",
      output: JSON.stringify({
        ok: true,
        capability_id: "plan.annotate_review",
        data: {
          inbox_entry_id: "inbox:reference:planA",
          stored_name: "混凝土工程施工方案（模型审查批注版-77087647）.docx",
          annotation_count: 13,
        },
      }),
    },
    {
      kind: "tool",
      key: "t3",
      turnId: "turn-1",
      callId: "c3",
      toolName: "plan_annotate_review",
      argsRaw: "{}",
      state: "ok",
      output: JSON.stringify({
        ok: true,
        capability_id: "plan.annotate_review",
        data: {
          inbox_entry_id: "inbox:reference:planB",
          stored_name: "钢筋工程施工方案（模型审查批注版-11223344）.docx",
          annotation_count: 5,
        },
      }),
    },
    {
      kind: "assistant",
      key: "a1",
      turnId: "turn-1",
      blocks: [{ kind: "text", text: "完成。" }],
      streaming: false,
      interrupted: false,
    },
  ];
  const { byTurnId } = collectTurnDeliverables(items, false);
  const turn = byTurnId.get("turn-1");
  assert.ok(turn);
  assert.equal(turn.docs.length, 2);
  assert.equal(turn.docs[0].storedName, "混凝土工程施工方案（模型审查批注版-77087647）.docx");
  assert.equal(turn.docs[0].annotationCount, 13);
  assert.equal(turn.docs[1].storedName, "钢筋工程施工方案（模型审查批注版-11223344）.docx");
});
