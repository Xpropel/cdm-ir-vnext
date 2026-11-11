# when_to_use
审查时把方案某段原文对应到图纸候选证据。给 inbox_entry_id，以及 paragraph_id（plan.read 返回）或 query（原文片段、构件编号、强度等级、带单位尺寸等，≤200 字），二者至少一个；可选 drawing_ids（正式图号如 06/33，或候选的 drawing_id；认不出的在 warnings 里列出）、limit（默认 10，最多 20，传更大值按 20 返回）。返回 plan{paragraph_id, section, text} 和 candidates[{drawing_id, drawing_number, drawing_title, fact_ref, property, value, raw_text, handles, match}]。只按具体字面量（C35、P6、BPB01、600mm、-3.100m 等）和专业术语对应，裸数字不算；同一图同一行文字只给一条（handles 已合并）。排序：有 handle 且术语/构件号命中的在前，其次有 handle 的字面量命中，再次无 handle 的术语命中；无 handle 的纯字面量命中只在别无候选时给出。match=term 为与方案段共享构件号或专业术语（可能同时命中数值），literal 为只命中编号/带单位数值。只读可同轮并行。

# do_not
候选不是结论，也没有数值置信度：是否冲突由模型比对 raw_text 后判断。只有候选、review.drawing_evidence_for_plan 返回的 handles / fact_refs，以及柱、板区格、编号板（如 BPB01）用 extract.column_extractor / extract.slab_extractor 取的 fact_ref 才能写进 review.findings.record。没命中不代表图纸没有，需要时用 review.drawing_evidence_for_plan 分页核查。
