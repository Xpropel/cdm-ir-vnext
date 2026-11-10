import assert from "node:assert/strict";
import { splitInjectedContext } from "./injectedContext.ts";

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

console.log("injectedContext.test.mjs passed");
