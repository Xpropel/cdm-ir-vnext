# goal
图纸解析是唯一结构化事实源；方案是模型直接阅读的原始待审文档。不得先把方案抽成参数再让规则引擎对账。模型用 plan.read 逐页读取原文，用 review.drawing_evidence_for_plan 逐页读取图纸解析事实，再自行形成结论。confidence、unresolved、decision_eligibility_reasons 只描述图纸证据质量，不得作为模型输入门槛。

# tool_combo
`plan.list` `plan.read` `review.drawing_evidence_for_plan` `ground.expand` `plan.annotate_review` `ui.state.get` `ui.catalog.sheets` `ui.show_sheet` `ui.show_plan_check`

# typical_sequence
1. plan.list 钉 original_name 与 inbox_entry_id
2. plan.read 按 offset 读取全部原文段落；图片内容没有进入模型上下文时必须声明未覆盖
3. review.drawing_evidence_for_plan 按 offset 读取图纸解析事实；可按对象类别或属性过滤，但不得按 confidence 丢弃
4. 模型逐条比较“方案原文声明”与“图纸 Ground 事实”，自行输出冲突、一致、范围不明或证据不足
5. 有 drawing_id 时可 ui.show_sheet；不得从方案文本反补图纸事实
6. 用户明确要批注副本时调用 plan.annotate_review；用原文 anchor_text 定位，只生成新 artifact，不改 inbox 原件
独立只读查询应同轮一起发出以减少往返。写类/展示独占并形成顺序栅栏；有前后依赖时分轮或走 playbook，勿现场编排 DAG，勿发明批量调用。

# stop_when
无核对意图；分别查询两侧；无 plan_doc；对不上文件名；对账 empty；已改方案文件；evidence_insufficient；human_review_required；tool_failed
