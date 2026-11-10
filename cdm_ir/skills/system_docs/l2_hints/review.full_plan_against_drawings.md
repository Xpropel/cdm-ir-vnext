# when_to_use
用户明确要求对一份已入库施工方案做完整审查时调用。必须先用 plan.list 取得真实 inbox_entry_id。审查以图纸 Ground 为事实源；方案只是待核声明。问题卡片分页返回：filters.limit 每页最多 20（传更大值按 20 返回），翻页把 filters.offset 设为 data.page.next_offset。卡片的 subject / scope 取自方案声明（没有方案声明时取自图纸事实），plan_claim 里不再重复；plan_claim 只含声明本身（fact_ref、property、operator、value、unit、modality、raw_text，及所在段落 paragraph_id / section_path），drawing_fact 与 review.drawing_evidence_for_plan 的卡片同形；空字段不返回。方案内部冲突的卡片用 related_plan_claims 列出与 plan_claim 冲突的其他方案声明（最多 3 条，每条 fact_ref 与 paragraph_id；related_plan_claim_count 为总数），其原文用 plan.locate 按 paragraph_id 读取，或用 ground.expand 按 fact_ref 取。coverage.include_details: true 时 coverage.drawing 列出各图纸覆盖记录的 extractor_id、drawing_id、region_id、status、candidate_count、unresolved_count（最多 20 条）。

# do_not
不要传文件路径、文件名或外部图纸数值。不要把 partial/unresolved 说成符合；完整覆盖未经 Ground 证明时不得报方案缺项或图纸缺项。普通单构件参数核对继续用 plan.cross_check。
