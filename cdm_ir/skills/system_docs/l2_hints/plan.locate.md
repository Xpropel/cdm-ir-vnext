# when_to_use
审查时把方案某段原文对应到图纸候选证据。给 inbox_entry_id，以及 paragraph_id（plan.read 返回）或 query（原文片段、构件编号、强度等级、尺寸等，≤200 字），二者至少一个；可选 drawing_ids、limit 1～20（默认 10）。返回 plan{paragraph_id, section, text} 和 candidates[{drawing_id, drawing_number, drawing_title, fact_ref, property, value, raw_text, handles, match}]；match=term 为术语/构件号命中，literal 为数字/文字命中。只读可同轮并行。

# do_not
候选不是结论，也没有数值置信度：是否冲突由模型比对 raw_text 后判断。只有候选或 review.drawing_evidence_for_plan 返回的 handles / fact_refs 才能写进 review.findings.record。没命中不代表图纸没有，需要时用 review.drawing_evidence_for_plan 分页核查。
