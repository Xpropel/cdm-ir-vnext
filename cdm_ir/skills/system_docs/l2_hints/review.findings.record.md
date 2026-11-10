# when_to_use
比对方案原文与图纸证据、确认有不妥之处后调用，把问题记进审查问题库（不是 Ground，可撤回）。每条给 title、severity（critical/high/medium/low）、category、reason、plan_anchor.quote 和 evidence[{drawing_id, handles 或 fact_refs, note}]。上限：findings≤20 条，withdraw_finding_ids≤20 条；title≤60 字，label≤16 字，reason≤400 字，suggestion≤200 字，quote≤200 字，note≤120 字；evidence 1～6 项（仅 plan_internal 可省略），每项 handles≤12。quote 逐字抄自 plan.read 原文（服务端去空白校验，失败为 quote_not_found）。drawing_id 也可写正式图号如 06/33；reason 里引用图纸用正式图号和图名，如 06/33《水池处筏板基础底板配筋图》。同一问题再记会更新 revision；撤回传 withdraw_finding_ids。记完用 ui.reveal_findings 在图上标出。独占执行。

# do_not
handles、fact_refs、drawing_id 只能抄自 review.drawing_evidence_for_plan、plan.locate 或 ground 检索结果，不得编造；不要传坐标。一条证据都解析不出图框时整条被拒（evidence_unresolved）。不要把问题当 Ground 事实或图纸结论写入。方案内嵌图片未转写，不能当已读内容引用。
