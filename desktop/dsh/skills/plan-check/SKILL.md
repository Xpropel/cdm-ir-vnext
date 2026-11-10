---
name: plan-check
description: 仅当用户明确要求核对/校核/比对施工方案与图纸的一致性时加载（「帮我核对方案和图纸是否一致」「校核板厚一致性」「对一下方案和图纸」）。两侧分别查询不要加载（「方案里板厚多少」「方案和图纸分别怎么说」）——走 plan.search/plan.sections 与 extract.*。问候、只问图面、轴网/洞口/3D、无一致性意图时不要加载。
---

# 只读铁律

校核只读。不得改 inbox 方案文件、不得调用 plan.intake、不得 write/edit 方案原文。
核对流程只用 `plan.*` 与 `ui.show_plan_check`。不要用 bash / 文件系统工具翻工具结果溢出文件。

# 激活边界

- 激活：明确要求核对/校核/比对**一致性**（是否一致、按图查方案、对一下方案和图纸）。
- 不激活：只问一侧，或问两侧各自怎么写（「分别怎么说」「各自多少」）。那不是一致性核对，不要 `skill` 本卡，不要 `plan.cross_check`，不要 `ui.show_plan_check`。

# 流程

1. plan.list 钉 stored_name / original_name，对不上就停
2. plan.cross_check（混凝土=concrete_grade）。一轮看总量与 P0/P1，其余只回 finding_id
3. 黄/红/不足：plan.search 取 quote；有 drawing_id 则 ui.show_sheet
4. ui.show_plan_check(plan_filename 原样, findings=引擎 finding_id) 上屏。不要对账分页空转。做到 show 后收口，不要并行再开一路核对
5. 以图为准；P0 标出；资料不足占多数不得说「基本一致」或「符合」，只写「无法判定」；待人确认
