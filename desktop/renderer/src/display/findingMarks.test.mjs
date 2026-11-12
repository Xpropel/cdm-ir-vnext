import assert from "node:assert/strict";
import {
  BASIS_LABELS,
  CATEGORY_LABELS,
  CHIP_MAX_WIDTH,
  SEVERITY_LABELS,
  SHOWN_IDS_MAX,
  applyRevealMode,
  basisMemberText,
  basisSummary,
  boxInsideView,
  categoryLabel,
  clipBoxToView,
  chipText,
  compareMarks,
  estimateChipWidth,
  findingAtWorld,
  findingMarkFrom,
  focusBoxForBoxes,
  focusFrameForBoxes,
  formalSheetNumber,
  groupFindingsByDrawing,
  marksInView,
  mergeMarks,
  mostSevereMark,
  normalizeRevealCommand,
  normalizeSeverity,
  normalizeStoredFindings,
  normalizeWorldBox,
  placeChips,
  revealFocusFrames,
  severityLabel,
  severityRank,
  sheetHeading,
  sheetNumbersOf,
  shownFindingIds,
  unionWorldBox,
} from "./findingMarks.ts";
import { chooseFocusViewport, containZoom, drawerFreeRect, viewportForWorldBox, worldBoxToLocalRect } from "./coords.ts";

// ── Enums and Chinese labels (spec §1) ───────────────────────────────────────
assert.deepEqual(SEVERITY_LABELS, { critical: "严重", high: "高", medium: "中", low: "低" });
assert.deepEqual(CATEGORY_LABELS, {
  drawing_conflict: "与图纸冲突",
  missing_in_plan: "图纸要求方案未写",
  scope_mismatch: "适用范围不符",
  plan_internal: "方案内部矛盾",
  needs_confirmation: "证据不足，需人工确认",
});
assert.equal(severityLabel("HIGH"), "高", "severity matching is case-insensitive");
assert.equal(normalizeSeverity("P0"), "medium", "unknown severities render as medium, never crash");
assert.equal(categoryLabel("scope_mismatch"), "适用范围不符");
assert.equal(categoryLabel("something_new"), "something_new", "unknown categories show their raw value");
assert.equal(categoryLabel(""), "未分类");
assert.equal(categoryLabel("toString"), "toString", "prototype keys are not labels");
assert.ok(
  severityRank("critical") > severityRank("high")
    && severityRank("high") > severityRank("medium")
    && severityRank("medium") > severityRank("low"),
);
assert.equal(chipText({ severity: "high", label: "筏板厚度" }), "高 · 筏板厚度");

// ── Sheet numbers: drawers cite "06/33 水池处…", not the internal drawing id ──
assert.equal(formalSheetNumber("6/33"), "06/33");
assert.equal(formalSheetNumber(" 06 / 33 "), "06/33");
assert.equal(formalSheetNumber("7/120"), "007/120", "padded to the total's width");
assert.equal(formalSheetNumber("结施-06"), "结施-06", "other numbering schemes pass through");
assert.equal(formalSheetNumber("  "), null);
assert.equal(formalSheetNumber(6), null);
assert.equal(sheetHeading("6D8D4", "06/33", "水池处筏板基础底板配筋图"), "06/33 水池处筏板基础底板配筋图");
assert.equal(sheetHeading("6D8D4", null, "水池处筏板基础底板配筋图"), "6D8D4 水池处筏板基础底板配筋图");
assert.equal(sheetHeading("6D8D4", "", null), "6D8D4");

// ── reveal_findings payload (spec §3, verbatim) ──────────────────────────────
const SPEC_COMMAND = {
  action: "reveal_findings",
  request_id: "display:s1:t1:c1",
  session_ref: "s1",
  turn_id: "t1",
  call_id: "c1",
  project_id: "official-structure",
  drawing_id: "6D8D4",
  resolved_title: "水池处筏板基础底板配筋图",
  region_id: null,
  render_kind: "sheet",
  overlay_mode: "replace",
  items: [{
    finding_id: "rf-0123456789ab",
    label: "筏板厚度",
    title: "方案未写明 BPB01 筏板厚度 600mm",
    severity: "high",
    category: "missing_in_plan",
    reason: "图纸 06/33 说明第 1 条写明筏板 C35、厚 600mm。",
    suggestion: "补充 BPB01 编号、厚度和所在轴区。",
    plan_quote: "基础筏板属大体积混凝土",
    plan_section: "3.1混凝土质量要求",
    plan_title: "混凝土工程施工方案",
    boxes: [[45277.4695, 149649.8138, 45348.2283, 149656.8335]],
  }],
  focus_finding_id: "rf-0123456789ab",
  focus_bbox: [45200.0, 149600.0, 45420.0, 149700.0],
};

{
  const parsed = normalizeRevealCommand(SPEC_COMMAND);
  assert.equal(parsed.ok, true);
  const { reveal } = parsed;
  assert.equal(reveal.request_id, "display:s1:t1:c1");
  assert.equal(reveal.project_id, "official-structure");
  assert.equal(reveal.drawing_id, "6D8D4");
  assert.equal(reveal.render_kind, "sheet");
  assert.equal(reveal.region_id, null);
  assert.equal(reveal.overlay_mode, "replace");
  assert.equal(reveal.resolved_title, "水池处筏板基础底板配筋图");
  assert.equal(reveal.focus_finding_id, "rf-0123456789ab");
  assert.deepEqual(reveal.focus_bbox, [45200.0, 149600.0, 45420.0, 149700.0]);
  assert.equal(reveal.drawing_number, null);
  assert.equal(normalizeRevealCommand({ ...SPEC_COMMAND, drawing_number: "6/33" }).reveal.drawing_number, "06/33");
  assert.equal(reveal.items.length, 1);
  const [item] = reveal.items;
  assert.equal(item.drawing_id, "6D8D4");
  assert.equal(item.severity, "high");
  assert.equal(item.label, "筏板厚度");
  assert.equal(item.plan_quote, "基础筏板属大体积混凝土");
  assert.equal(item.plan_section, "3.1混凝土质量要求");
  assert.equal(item.revealed, true);
  assert.deepEqual(item.boxes, [[45277.4695, 149649.8138, 45348.2283, 149656.8335]]);
}

{
  // `mode` belongs to set_display_mode; only overlay_mode switches to append.
  const parsed = normalizeRevealCommand({ ...SPEC_COMMAND, overlay_mode: undefined, mode: "append" });
  assert.equal(parsed.reveal.overlay_mode, "replace");
  assert.equal(normalizeRevealCommand({ ...SPEC_COMMAND, overlay_mode: "append" }).reveal.overlay_mode, "append");
}

{
  // Swapped corners are normalized; junk items and junk boxes drop; ids dedupe.
  const parsed = normalizeRevealCommand({
    ...SPEC_COMMAND,
    focus_bbox: [10, 20, 0, 5],
    items: [
      { finding_id: "rf-a", title: "甲", severity: "critical", boxes: [[5, 9, 1, 2], [0, 0, "x", 1], null] },
      { title: "no id" },
      { finding_id: "rf-a", title: "duplicate" },
      "not an object",
    ],
  });
  assert.deepEqual(parsed.reveal.focus_bbox, [0, 5, 10, 20]);
  assert.equal(parsed.reveal.items.length, 1);
  assert.deepEqual(parsed.reveal.items[0].boxes, [[1, 2, 5, 9]]);
  assert.equal(parsed.reveal.items[0].label, "甲", "label falls back to the title");
}

assert.deepEqual(normalizeRevealCommand({ ...SPEC_COMMAND, drawing_id: "" }), { ok: false, reason: "invalid_input" });
assert.deepEqual(normalizeRevealCommand({ ...SPEC_COMMAND, items: {} }), { ok: false, reason: "invalid_input" });
assert.deepEqual(normalizeRevealCommand({ ...SPEC_COMMAND, action: "show_sheet" }), { ok: false, reason: "invalid_input" });
assert.equal(normalizeRevealCommand({ ...SPEC_COMMAND, items: undefined }).reveal.items.length, 0);
assert.equal(
  normalizeRevealCommand({ ...SPEC_COMMAND, render_kind: "working_set", region_id: null }).reveal.render_kind,
  "sheet",
  "a working set without a region cannot be shown; fall back to the full sheet",
);
assert.equal(
  normalizeRevealCommand({ ...SPEC_COMMAND, render_kind: "working_set", region_id: "主体1" }).reveal.render_kind,
  "working_set",
);

// ── Stored findings (spec §5) ────────────────────────────────────────────────
const STORED_ROW = {
  finding_id: "rf-111111111111",
  title: "图纸要求筏板 C35，方案写 C30",
  label: "筏板混凝土等级与图纸不符这条标签超过十六个字",
  severity: "critical",
  category: "drawing_conflict",
  reason: "…",
  suggestion: "…",
  plan_anchor: { section: "3.1混凝土质量要求", quote: "筏板采用C30" },
  inbox_entry_id: "inbox:reference:abcdef0123456789",
  recorded_at: "2026-11-10T03:00:00Z",
  status: "open",
  boxes: [[1, 1, 2, 2], [100, 100, 120, 110]],
  evidence: [
    { drawing_id: "6D8D4", drawing_title: "筏板配筋图", handles: ["6B8DC", "A8257"], note: "C35", boxes: [[1, 1, 2, 2]] },
    { drawing_id: "170A6", drawing_title: "基础平面图", handles: ["1F0"], note: null, boxes: [[100, 100, 120, 110]] },
  ],
};

{
  const mark = findingMarkFrom(STORED_ROW, "6D8D4");
  assert.equal(mark.label, "筏板混凝土等级与图纸不符这条标签", "labels are cut to 16 characters");
  assert.equal(Array.from(mark.label).length, 16);
  assert.equal(mark.plan_quote, "筏板采用C30", "plan_anchor is accepted when the flat fields are absent");
  assert.equal(mark.plan_section, "3.1混凝土质量要求");
  assert.deepEqual(mark.boxes, [[1, 1, 2, 2]], "only this drawing's evidence boxes");
  assert.deepEqual(mark.evidence[0].handles, ["6B8DC", "A8257"]);
  const unscoped = findingMarkFrom({ ...STORED_ROW, evidence: [] }, "6D8D4");
  assert.deepEqual(unscoped.boxes, [], "unscoped top-level boxes may mix sheets and are not trusted");
  const scoped = findingMarkFrom({ ...STORED_ROW, evidence: [] }, "6D8D4", { boxesAreForDrawing: true });
  assert.equal(scoped.boxes.length, 2, "a drawing-scoped payload's top-level boxes are trusted");
}

{
  const marks = normalizeStoredFindings({
    project_id: "official-structure",
    drawing_id: "6D8D4",
    findings: [
      { ...STORED_ROW, evidence: undefined, boxes: [[1, 1, 2, 2]] },
      { ...STORED_ROW, finding_id: "rf-withdrawn", status: "withdrawn" },
      { ...STORED_ROW },
    ],
  }, "6D8D4");
  assert.deepEqual(marks.map((mark) => mark.finding_id), ["rf-111111111111"], "withdrawn rows drop, ids dedupe");
  assert.deepEqual(marks[0].boxes, [[1, 1, 2, 2]]);
  assert.equal(normalizeStoredFindings({ data: { findings: [STORED_ROW] } }, "6D8D4").length, 1);
  assert.deepEqual(normalizeStoredFindings(null, "6D8D4"), []);
}

{
  const listing = groupFindingsByDrawing(
    {
      project_id: "official-structure",
      findings: [
        STORED_ROW,
        {
          ...STORED_ROW,
          finding_id: "rf-low",
          severity: "low",
          evidence: [{ ...STORED_ROW.evidence[0], drawing_number: "6/33" }],
        },
        { ...STORED_ROW, finding_id: "rf-plan", category: "plan_internal", evidence: [] },
        { ...STORED_ROW, finding_id: "rf-gone", status: "withdrawn" },
      ],
    },
    ["170A6", "6D8D4"],
  );
  assert.deepEqual(listing.groups.map((group) => group.drawing_id), ["170A6", "6D8D4"], "sheet order");
  assert.equal(listing.groups[1].drawing_title, "筏板配筋图");
  assert.equal(listing.groups[1].drawing_number, "06/33", "any row's evidence may name the sheet number");
  assert.equal(listing.groups[0].drawing_number, null);
  assert.deepEqual(sheetNumbersOf(listing.groups[1].marks), { "6D8D4": "06/33" });
  assert.deepEqual(listing.groups[1].marks.map((mark) => mark.finding_id), ["rf-111111111111", "rf-low"]);
  assert.deepEqual(listing.groups[0].marks[0].boxes, [[100, 100, 120, 110]], "each group gets its own sheet's boxes");
  assert.deepEqual(listing.unplaced.map((mark) => mark.finding_id), ["rf-plan"]);
  assert.equal(listing.total, 3, "a finding on two sheets counts once");
}

// ── Merge and reveal modes ───────────────────────────────────────────────────
const storedMark = findingMarkFrom(STORED_ROW, "6D8D4");
const revealedMark = findingMarkFrom(
  { finding_id: "rf-111111111111", title: "更新后的标题", label: "等级", severity: "high", boxes: [[1, 1, 3, 3]] },
  "6D8D4",
  { revealed: true, boxesAreForDrawing: true },
);
const otherMark = findingMarkFrom({ finding_id: "rf-222222222222", title: "乙", severity: "low", boxes: [[5, 5, 6, 6]] }, "6D8D4", {
  boxesAreForDrawing: true,
});

{
  const merged = mergeMarks([storedMark, otherMark], [revealedMark]);
  assert.deepEqual(merged.map((mark) => mark.finding_id), ["rf-111111111111", "rf-222222222222"]);
  const [first] = merged;
  assert.equal(first.title, "更新后的标题", "the revealed copy wins");
  assert.equal(first.severity, "high");
  assert.deepEqual(first.boxes, [[1, 1, 3, 3]]);
  assert.equal(first.revealed, true);
  assert.deepEqual(first.evidence[0].handles, ["6B8DC", "A8257"], "stored evidence survives the merge");
  assert.equal(first.plan_quote, "筏板采用C30", "fields the reveal lacks are kept");
  assert.equal(first.inbox_entry_id, "inbox:reference:abcdef0123456789");
}

// ── Model recognitions behind the cited handles (assist_basis) ──────────────
{
  const stamped = findingMarkFrom(
    {
      ...STORED_ROW,
      assist_basis: [
        { status: "unverified", label: "模型识别·待核对", category: "wall", drawing_id: "6D8D4" },
        { status: "verified", label: "模型识别·已核对", category: "wall_column", mark: "YBZ-1", drawing_id: "6D8D4" },
        { status: "verified", label: "模型识别·已核对", category: "wall_column", mark: "YBZ-1", drawing_id: "6D8D4" },
        { status: "odd", category: "slab_part", mark: "B1" },
        "junk",
      ],
    },
    "6D8D4",
  );
  assert.deepEqual(
    stamped.assist_basis.map((entry) => [entry.verified, entry.label, basisMemberText(entry)]),
    [
      [true, "模型识别·已核对", "墙柱 YBZ-1"],
      [false, "模型识别·待核对", "墙身"],
      [false, BASIS_LABELS.clue, "slab_part B1"],
    ],
    "verified first, repeats folded, anything else is a clue",
  );
  assert.deepEqual(storedMark.assist_basis, [], "no stamp, no basis");
  assert.equal(basisSummary(stamped.assist_basis), "含模型识别线索");
  assert.equal(basisSummary(stamped.assist_basis.slice(0, 1)), "模型识别·已核对");
  assert.equal(basisSummary([]), null);
  const [merged] = mergeMarks([stamped], [revealedMark]);
  assert.equal(merged.assist_basis.length, 3, "a reveal (no basis) keeps the stored basis");
}

{
  const first = { request_id: "r1", drawing_id: "6D8D4", items: [storedMark], focus_finding_id: "rf-111111111111" };
  const elsewhere = { request_id: "r0", drawing_id: "170A6", items: [], focus_finding_id: null };
  const second = { request_id: "r2", drawing_id: "6D8D4", items: [otherMark], focus_finding_id: null };
  const replaced = applyRevealMode({ "6D8D4": first, "170A6": elsewhere }, second, "replace");
  assert.deepEqual(Object.keys(replaced), ["6D8D4"], "replace clears every drawing's earlier reveal");
  assert.equal(replaced["6D8D4"].items.length, 1);
  const appended = applyRevealMode({ "6D8D4": first, "170A6": elsewhere }, second, "append");
  assert.deepEqual(Object.keys(appended).sort(), ["170A6", "6D8D4"]);
  assert.deepEqual(appended["6D8D4"].items.map((mark) => mark.finding_id), ["rf-111111111111", "rf-222222222222"]);
  assert.equal(appended["6D8D4"].request_id, "r2");
  assert.equal(appended["6D8D4"].focus_finding_id, "rf-111111111111", "append keeps the earlier focus when none is given");
  assert.deepEqual(applyRevealMode({}, second, "append"), { "6D8D4": second });
}

// ── Geometry ─────────────────────────────────────────────────────────────────
const VIEW_6D8D4 = [44518.216973, 148906.851128, 45707.216973, 149747.851128];
const NOTE_6B8DC = [45277.46950441073, 149649.81377979647, 45348.22827394673, 149656.83349899648];
const NOTE_A8257 = [45285.93828602794, 149641.5922506415, 45395.02472239594, 149648.6119698415];

assert.deepEqual(normalizeWorldBox([3, 4, 1, 2]), [1, 2, 3, 4]);
assert.equal(normalizeWorldBox([1, 2, 3]), null);
assert.equal(normalizeWorldBox([1, 2, null, 4]), null, "null is not zero");
assert.deepEqual(unionWorldBox([NOTE_6B8DC, NOTE_A8257]), [
  NOTE_6B8DC[0], NOTE_A8257[1], NOTE_A8257[2], NOTE_6B8DC[3],
]);
assert.equal(unionWorldBox([]), null);
assert.ok(boxInsideView(NOTE_6B8DC, VIEW_6D8D4));
assert.ok(boxInsideView(VIEW_6D8D4, VIEW_6D8D4), "the frame itself is inside its own view");
assert.equal(boxInsideView([45700, 149700, 45800, 149740], VIEW_6D8D4), false);

{
  const focus = focusBoxForBoxes([NOTE_6B8DC, NOTE_A8257], VIEW_6D8D4);
  const union = unionWorldBox([NOTE_6B8DC, NOTE_A8257]);
  const width = union[2] - union[0];
  const minSide = 0.18 * (VIEW_6D8D4[3] - VIEW_6D8D4[1]);
  assert.ok(Math.abs(focus[2] - focus[0] - width * 1.8) < 1e-6, "40% margin on each side horizontally");
  assert.ok(Math.abs(focus[3] - focus[1] - minSide) < 1e-6, "two text lines are shorter than the 18% minimum side");
  assert.ok(Math.abs((focus[0] + focus[2]) / 2 - (union[0] + union[2]) / 2) < 1e-6, "centred on the boxes");
  assert.ok(boxInsideView(focus, VIEW_6D8D4));
  const single = focusBoxForBoxes([NOTE_6B8DC], VIEW_6D8D4);
  assert.ok(Math.abs(single[2] - single[0] - minSide) < 1e-6, "one note line still gets 18% of the short side across");
  assert.ok(Math.abs(single[3] - single[1] - minSide) < 1e-6, "and 18% of the short side down");
  const corner = focusBoxForBoxes([[45700, 149740, 45707, 149747]], VIEW_6D8D4);
  assert.ok(boxInsideView(corner, VIEW_6D8D4), "a box in the frame corner is shifted back inside");
  assert.ok(Math.abs(corner[2] - VIEW_6D8D4[2]) < 1e-6 && Math.abs(corner[3] - VIEW_6D8D4[3]) < 1e-6);
  assert.deepEqual(focusBoxForBoxes([VIEW_6D8D4], VIEW_6D8D4), VIEW_6D8D4, "never larger than the frame");
  assert.equal(focusBoxForBoxes([], VIEW_6D8D4), null);
}

{
  // A reveal offers frames best first: every box together, then the most
  // severe finding alone (a named focus only wins a severity tie). The bridge's
  // tight focus_bbox only stands in when no item has a box.
  const scoped = { boxesAreForDrawing: true };
  const lineA = findingMarkFrom({ finding_id: "rf-a", title: "甲", severity: "high", boxes: [NOTE_6B8DC] }, "6D8D4", scoped);
  const lineB = findingMarkFrom({ finding_id: "rf-b", title: "乙", severity: "critical", boxes: [NOTE_A8257] }, "6D8D4", scoped);
  const corner = [44530, 148920, 44560, 148930];
  const farCorner = findingMarkFrom({ finding_id: "rf-c", title: "丙", severity: "low", boxes: [corner] }, "6D8D4", scoped);
  const otherHigh = findingMarkFrom({ finding_id: "rf-e", title: "戊", severity: "high", boxes: [corner] }, "6D8D4", scoped);
  const frames = revealFocusFrames([lineA, lineB], "rf-a", VIEW_6D8D4);
  assert.deepEqual(
    frames.map((item) => item.frame),
    [focusBoxForBoxes([NOTE_6B8DC, NOTE_A8257], VIEW_6D8D4), focusBoxForBoxes([NOTE_A8257], VIEW_6D8D4)],
    "together first, then the critical finding although the high one is named",
  );
  assert.deepEqual(frames[0].keep, unionWorldBox([NOTE_6B8DC, NOTE_A8257]), "keep is the bare boxes, not the margins");
  assert.deepEqual(
    revealFocusFrames([lineA, farCorner], "rf-c", VIEW_6D8D4)[1].frame,
    focusBoxForBoxes([NOTE_6B8DC], VIEW_6D8D4),
    "a named low finding does not displace the high one",
  );
  assert.equal(mostSevereMark([lineA, otherHigh], "rf-e").finding_id, "rf-e", "equally severe: the named focus");
  assert.equal(mostSevereMark([otherHigh, lineA], null).finding_id, "rf-a", "no focus: list order (newest, then id)");
  assert.equal(mostSevereMark([], "rf-a"), null);
  const bridgeFocus = [45200.0, 149600.0, 45420.0, 149700.0];
  assert.deepEqual(
    revealFocusFrames([lineA], "rf-a", VIEW_6D8D4, bridgeFocus),
    [{ frame: focusBoxForBoxes([NOTE_6B8DC], VIEW_6D8D4), keep: NOTE_6B8DC }],
    "one boxed finding: one frame, and item boxes win over focus_bbox",
  );
  const unboxed = findingMarkFrom({ finding_id: "rf-d", title: "丁" }, "6D8D4");
  assert.deepEqual(
    revealFocusFrames([unboxed], "rf-d", VIEW_6D8D4, bridgeFocus),
    [{ frame: focusBoxForBoxes([bridgeFocus], VIEW_6D8D4), keep: bridgeFocus }],
  );
  assert.deepEqual(revealFocusFrames([unboxed], "rf-d", VIEW_6D8D4), []);
  const straddling = focusFrameForBoxes([[45700, 149740, 45800, 149760]], VIEW_6D8D4);
  assert.deepEqual(straddling.keep, [45700, 149740, VIEW_6D8D4[2], VIEW_6D8D4[3]], "keep is what the frame draws");
}

{
  // 04/33 (84194) from the live run: the model named a medium finding on the
  // left, and the high 缺抗裂剂要求 mark landed under the open chat drawer.
  // Boxes, frame and render size are the bridge's own numbers.
  const view = [42055.034553, 149195.058023, 42896.034553, 149789.058023];
  const pixels = [4862, 3434];
  const scoped = { boxesAreForDrawing: true };
  const high = findingMarkFrom({
    finding_id: "rf-7e9e9774bc0f", title: "缺抗裂剂要求", severity: "high",
    boxes: [[42265.0791, 149390.7736, 42375.5323, 149395.3758]],
  }, "84194", scoped);
  const raft = findingMarkFrom({
    finding_id: "rf-1a25d1477727", title: "600mm筏板定大体积", severity: "medium",
    boxes: [[42269.8101, 149513.1611, 42313.9914, 149517.7633]],
  }, "84194", scoped);
  const slag = findingMarkFrom({
    finding_id: "rf-930b19dfed30", title: "矿渣粉掺量缺", severity: "medium",
    boxes: [[42088.4078, 149341.2211, 42194.3457, 149345.8191], [42084.6299, 149305.9824, 42175.2015, 149310.5846]],
  }, "84194", scoped);
  const marks = [high, raft, slag];
  // 1440×860 window: canvas wrap below the 48 px titlebar; chat drawer
  // min(480, 25vw) = 360 wide at right: 1vw = 14.4; file drawer 21vw = 302.4.
  const wrap = { left: 0, top: 48, right: 1440, bottom: 860, width: 1440, height: 812 };
  const chrome = { top: 48, bottom: 56 };
  const chat = { left: 1065.6, top: 58, right: 1425.6, bottom: 850, width: 360 };
  const files = { left: 14.4, top: 58, right: 316.8, bottom: 850, width: 302.4 };
  const options = {
    marginPx: 32,
    maxZoom: 2.5,
    minZoom: 0.05,
    minVisibleFraction: 0.25,
    floorZoom: containZoom(pixels, 0, wrap.width, wrap.height),
  };
  const onScreen = (viewport, safe) => marks.every((mark) => mark.boxes.every((box) => {
    const rect = worldBoxToLocalRect(box, viewport, view, pixels, 0);
    return rect.left >= safe.left && rect.left + rect.width <= safe.left + safe.width
      && rect.top >= safe.top && rect.top + rect.height <= safe.top + safe.height;
  }));
  const chatOpen = drawerFreeRect(wrap, null, chat, chrome);
  const named = viewportForWorldBox(focusBoxForBoxes(slag.boxes, view), view, pixels, 0, chatOpen, options);
  const hidden = worldBoxToLocalRect(high.boxes[0], named, view, pixels, 0);
  assert.ok(hidden.left + hidden.width > chat.left, "the old framing of the named finding hid the high one");
  const frames = revealFocusFrames(marks, "rf-930b19dfed30", view);
  assert.deepEqual(frames[1].keep, high.boxes[0], "the fallback is the high finding, not the named medium one");
  for (const [label, safe] of [
    ["chat drawer open", chatOpen],
    ["both drawers open", drawerFreeRect(wrap, files, chat, chrome)],
  ]) {
    const chosen = chooseFocusViewport(frames, view, pixels, 0, safe, options);
    assert.equal(chosen.index, 0, `${label}: all three fit at fit-to-window zoom or closer`);
    assert.ok(chosen.viewport.zoom >= options.floorZoom - 1e-9, `${label}: never further out than fit-to-window`);
    assert.ok(onScreen(chosen.viewport, safe), `${label}: every mark clear of the drawers`);
  }
  // A low finding at the far right edge spreads the reveal across the sheet:
  // the union no longer fits beside the chat drawer, so the high finding is
  // framed alone and centred in the visible area.
  const edge = findingMarkFrom({
    finding_id: "rf-edge", title: "图边说明", severity: "low",
    boxes: [[42860, 149700, 42890, 149705]],
  }, "84194", scoped);
  const spread = revealFocusFrames([...marks, edge], "rf-edge", view);
  const chosen = chooseFocusViewport(spread, view, pixels, 0, chatOpen, options);
  assert.equal(chosen.index, 1);
  const shown = worldBoxToLocalRect(high.boxes[0], chosen.viewport, view, pixels, 0);
  assert.ok(Math.abs(shown.left + shown.width / 2 - (chatOpen.left + chatOpen.width / 2)) < 1e-6, "most severe centred");
  assert.ok(shown.left + shown.width <= chat.left, "and left of the chat drawer");
}

{
  // A working set frames part of the sheet: outside boxes drop, straddling ones clip.
  const workingSet = [0, 0, 100, 50];
  assert.deepEqual(clipBoxToView([90, 40, 120, 60], workingSet), [90, 40, 100, 50]);
  assert.equal(clipBoxToView([120, 60, 130, 70], workingSet), null);
  assert.deepEqual(clipBoxToView([10, 10, 10, 20], workingSet), [10, 10, 10, 20], "zero-width boxes survive");
  const inside = findingMarkFrom({ finding_id: "rf-in", title: "内", boxes: [[10, 10, 20, 20], [200, 200, 210, 210]] }, "D", {
    boxesAreForDrawing: true,
  });
  const outside = findingMarkFrom({ finding_id: "rf-out", title: "外", boxes: [[200, 200, 210, 210]] }, "D", {
    boxesAreForDrawing: true,
  });
  const shown = marksInView([inside, outside], workingSet);
  assert.deepEqual(shown.map((mark) => mark.finding_id), ["rf-in"]);
  assert.deepEqual(shown[0].boxes, [[10, 10, 20, 20]]);
  assert.equal(inside.boxes.length, 2, "the input marks are not mutated");
  assert.deepEqual(marksInView([inside], null), []);
}

{
  const big = findingMarkFrom({ finding_id: "rf-big", title: "大框", severity: "critical", boxes: [[0, 0, 100, 100]] }, "D", {
    boxesAreForDrawing: true,
  });
  const small = findingMarkFrom({ finding_id: "rf-small", title: "小框", severity: "low", boxes: [[40, 40, 50, 50]] }, "D", {
    boxesAreForDrawing: true,
  });
  assert.equal(findingAtWorld([big, small], 45, 45)?.finding_id, "rf-small", "the nested small box stays clickable");
  assert.equal(findingAtWorld([big, small], 10, 10)?.finding_id, "rf-big");
  assert.equal(findingAtWorld([big, small], 101, 50), null);
  assert.equal(findingAtWorld([big, small], 101, 50, 2)?.finding_id, "rf-big", "the pad widens thin boxes");
}

{
  const many = Array.from({ length: 60 }, (_, index) =>
    findingMarkFrom(
      { finding_id: `rf-${String(index).padStart(3, "0")}`, title: "t", severity: index === 59 ? "critical" : "low", boxes: [[0, 0, 1, 1]] },
      "D",
      { boxesAreForDrawing: true },
    ),
  );
  const unboxed = findingMarkFrom({ finding_id: "rf-nobox", title: "t", severity: "critical" }, "D");
  const ids = shownFindingIds([...many, unboxed]);
  assert.equal(ids.length, SHOWN_IDS_MAX);
  assert.equal(ids[0], "rf-059", "most severe first, so truncation drops the least severe");
  assert.ok(!ids.includes("rf-nobox"), "marks without a box on this sheet are not shown");
  assert.deepEqual([...many].sort(compareMarks)[0].finding_id, "rf-059");
}

// ── Chip placement (screen space) ────────────────────────────────────────────
const overlapping = (a, b) =>
  a.left < b.left + b.width && b.left < a.left + a.width && a.top < b.top + b.height && b.top < a.top + a.height;

{
  // 06/33: two findings on consecutive note lines. Above the lower line is
  // the upper line's box, so that chip drops below its own box instead of
  // covering the upper line's text.
  const upper = { left: 100, top: 100, width: 140, height: 16 };
  const lower = { left: 100, top: 118, width: 180, height: 16 };
  const chips = placeChips(
    [
      { id: "upper", anchor: upper, width: 90, height: 18 },
      { id: "lower", anchor: lower, width: 100, height: 18 },
    ],
    [upper, lower],
  );
  assert.deepEqual(chips[0], { id: "upper", left: 100, top: 100 - 18 - 2, width: 90, height: 18 }, "free above: sit there");
  assert.deepEqual(chips[1], { id: "lower", left: 100, top: 118 + 16 + 2, width: 100, height: 18 }, "above is taken: below");
  for (const chip of chips) {
    for (const box of [upper, lower]) assert.ok(!overlapping(chip, box), `chip ${chip.id} covers no box`);
  }
  assert.ok(!overlapping(chips[0], chips[1]));
}

{
  // Boxes right above and right below: the chip goes left of its box.
  const target = { left: 300, top: 200, width: 120, height: 16 };
  const above = { left: 280, top: 170, width: 200, height: 26 };
  const below = { left: 280, top: 220, width: 200, height: 26 };
  const [chip] = placeChips([{ id: "t", anchor: target, width: 80, height: 18 }], [target, above, below]);
  assert.deepEqual(chip, { id: "t", left: 300 - 80 - 2, top: 200, width: 80, height: 18 });
}

{
  // A placed chip is an obstacle too: side-by-side boxes do not stack chips.
  const a = { left: 100, top: 400, width: 40, height: 16 };
  const b = { left: 160, top: 400, width: 40, height: 16 };
  const chips = placeChips(
    [
      { id: "a", anchor: a, width: 100, height: 18 },
      { id: "b", anchor: b, width: 100, height: 18 },
    ],
    [a, b],
  );
  assert.equal(chips[0].top, 400 - 18 - 2);
  assert.equal(chips[1].top, 400 + 16 + 2, "b's chip would cover a's chip above, so it goes below");
}

{
  // At the top edge of the visible canvas the chip goes below rather than under the chrome.
  const atEdge = { left: 50, top: 50, width: 100, height: 16 };
  const [chip] = placeChips([{ id: "e", anchor: atEdge, width: 80, height: 18 }], [atEdge], {
    bounds: { left: 0, top: 48, width: 800, height: 600 },
  });
  assert.equal(chip.top, 50 + 16 + 2);
}

{
  // Hemmed in on every side (full-sheet zoom): the least-covered spot wins.
  const target = { left: 300, top: 300, width: 100, height: 16 };
  const crowd = [
    target,
    { left: 300, top: 290, width: 10, height: 8 },
    { left: 290, top: 318, width: 200, height: 30 },
    { left: 200, top: 295, width: 98, height: 30 },
  ];
  const [chip] = placeChips([{ id: "t", anchor: target, width: 80, height: 18 }], crowd);
  assert.equal(chip.top, 300 - 18 - 2, "only a corner of the spot above is covered");
}

assert.ok(estimateChipWidth("高 · 筏板厚度") > estimateChipWidth("H · ABCD"));
assert.equal(estimateChipWidth(`高 · ${"筏".repeat(40)}`), CHIP_MAX_WIDTH, "CSS caps the chip width");

console.log("findingMarks.test.mjs passed");
