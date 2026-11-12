# when_to_use
调用前先用 ui.catalog.sheets 看图纸目录、ui.state.get 看用户当前在看的图，按问题挑相关的图写进 drawing_ids（必填，写目录里的 drawing_id，标题栏图号如 10/33 也认），每次最多 5 张，看更多图就分批调用；只返回这几张图的内容和它们明确引用的跨图内容（柱号对应的柱表行、取自说明的值）。
审查时把方案某段原文对应到图纸候选证据。给 inbox_entry_id，以及 paragraph_id（plan.read 返回）或 query（原文片段、构件编号、强度等级、带单位尺寸等，≤200 字），二者至少一个；drawing_ids 必填（1～5 张，写目录的 drawing_id，标题栏图号如 03/12 也认；认不出的直接报错并列出目录；所给图之外也有候选时 warnings 写明在哪些图，next_hints 给出同参换图的调用，照它再调）；可选 limit（默认 10，最多 20，传更大值按 20 返回）。返回 plan{paragraph_id, section, text} 和 candidates[{drawing_id, drawing_number, drawing_title, fact_ref, property, value, raw_text, handles, match}]。只按具体字面量（C30、P10、KL2、350mm、-1.200m 等）和专业术语对应，裸数字不算；同一图同一行文字只给一条（handles 已合并）。排序：有 handle 且术语/构件号命中的在前，其次有 handle 的字面量命中，再次无 handle 的术语命中；无 handle 的纯字面量命中只在别无候选时给出。match=term 为与方案段共享构件号或专业术语（可能同时命中数值），literal 为只命中编号/带单位数值。只读可同轮并行。

# do_not
候选不是结论，也没有数值置信度：是否冲突由模型比对 raw_text 后判断。只有候选、review.drawing_evidence_for_plan 返回的 handles / fact_refs，以及柱、板区格、编号板（如某编号筏板）用 extract.column_extractor / extract.slab_extractor 取的 fact_ref 才能写进 review.findings.record。没命中不代表图纸没有，需要时用 review.drawing_evidence_for_plan 分页核查。
