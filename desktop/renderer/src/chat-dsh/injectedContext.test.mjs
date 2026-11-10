import assert from "node:assert/strict";
import { splitInjectedContext, titleWithoutInjectedContext } from "./injectedContext.ts";

const planLine = "（当前方案库 共 1 份：inbox_entry_id=inbox:reference:4f2a title=混凝土工程施工方案 original_name=混凝土方案.docx）";
const plan = splitInjectedContext(`${planLine}\n帮我审查这份方案`);
assert.equal(plan.text, "帮我审查这份方案");
assert.deepEqual(plan.contexts, [{ kind: "plan", label: "已附方案库信息", line: planLine }]);

const nested = splitInjectedContext("（当前方案库 共 1 份：inbox_entry_id=e1 title=筏板方案（修订版））\n审查一下");
assert.equal(nested.text, "审查一下", "a title's own parentheses stay inside the hidden line");

const pick = splitInjectedContext("（当前点选 handle=6B8DC drawing_id=6D8D4 kind=text bbox=1,2,3,4 point=2,3）\n这个对象是什么？\n第二行");
assert.equal(pick.text, "这个对象是什么？\n第二行");
assert.equal(pick.contexts[0].kind, "pick");
assert.equal(pick.contexts[0].label, "已附点选信息");

const region = splitInjectedContext("（当前框选 drawing_id=6D8D4 bbox=0,0,10,10）\r\n这些构件的截面");
assert.equal(region.text, "这些构件的截面");
assert.equal(region.contexts[0].kind, "region");

const empty = splitInjectedContext("（当前未选中任何对象：画布上没有 active_object，drawing_id=6D8D4）\n这个是什么");
assert.equal(empty.text, "这个是什么");
assert.equal(empty.contexts[0].label, "已附选中状态");

const stacked = splitInjectedContext("（当前点选 handle=1）\n（当前点选 handle=1）\n这个");
assert.equal(stacked.text, "这个");
assert.equal(stacked.contexts.length, 1);

assert.deepEqual(splitInjectedContext("普通问题"), { text: "普通问题", contexts: [] });
assert.deepEqual(
  splitInjectedContext("请解释（当前点选）是什么"),
  { text: "请解释（当前点选）是什么", contexts: [] },
  "a marker the user typed mid-sentence is their text",
);
assert.deepEqual(
  splitInjectedContext(planLine),
  { text: planLine, contexts: [] },
  "a turn that is nothing but context keeps showing it",
);
assert.deepEqual(splitInjectedContext(""), { text: "", contexts: [] });
for (const typed of ["（当前框选的这些构件）\n请统计数量", "（当前点选的柱子）\n是什么截面？", "（当前方案库里有几份）\n列一下"]) {
  assert.deepEqual(
    splitInjectedContext(typed),
    { text: typed, contexts: [] },
    "a marker not followed by a space or ： is the user's own line",
  );
}

assert.equal(titleWithoutInjectedContext("（当前点选 handle=1 drawing_id=6D8D4）\n这个对象是什么？"), "这个对象是什么？");
assert.equal(
  titleWithoutInjectedContext("（当前点选 handle=6B8DC drawing_id=6D8D4）这个对象是什么"),
  "这个对象是什么",
  "older titles glued the context line to the turn",
);
assert.equal(
  titleWithoutInjectedContext("（当前点选 handle=1）这个（选中的）"),
  "这个（选中的）",
  "a glued title ends the context at its own ）, not the user's",
);
assert.equal(titleWithoutInjectedContext("（当前方案库 共 1 份：inbox_entry_id=e1 title=筏板方案（修订版））审查一下"), "审查一下");
assert.equal(titleWithoutInjectedContext("（当前方案库 共 1 份：title=甲）（当前框选 bbox=0,0,1,1）这些构件"), "这些构件");
assert.equal(
  titleWithoutInjectedContext("（当前点选 handle=6B8DC drawing_id=6D8D4 kind=te"),
  "点选对象提问",
  "a context line cut before its ） names the kind of context instead of the user's words",
);
assert.equal(titleWithoutInjectedContext(planLine), "方案库相关提问");
assert.equal(titleWithoutInjectedContext("（当前未选中任何对象：画布上没有 active_object，drawing_i"), "未选中对象时的提问");
assert.equal(titleWithoutInjectedContext("（当前框选 drawing_id=6D8D4 bbox=0,0,10,10）"), "框选范围提问");
assert.equal(
  titleWithoutInjectedContext("（当前点选的柱子）是什么截面？"),
  "（当前点选的柱子）是什么截面？",
  "genuine text that starts with a marker is kept",
);
assert.equal(titleWithoutInjectedContext("（当前框选的这些构件）请统计数量"), "（当前框选的这些构件）请统计数量");
assert.equal(titleWithoutInjectedContext("请解释（当前点选）是什么"), "请解释（当前点选）是什么");
assert.equal(titleWithoutInjectedContext("新对话"), "新对话");
assert.equal(titleWithoutInjectedContext(""), "");

console.log("injectedContext.test.mjs passed");
