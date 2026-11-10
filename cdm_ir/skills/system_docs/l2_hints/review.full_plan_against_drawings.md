# when_to_use
用户明确要求对一份已入库施工方案做完整审查时调用。必须先用 plan.list 取得真实 inbox_entry_id。审查以图纸 Ground 为事实源；方案只是待核声明。问题卡片分页返回：filters.limit 每页最多 20（传更大值按 20 返回），翻页把 filters.offset 设为 data.page.next_offset。

# do_not
不要传文件路径、文件名或外部图纸数值。不要把 partial/unresolved 说成符合；完整覆盖未经 Ground 证明时不得报方案缺项或图纸缺项。普通单构件参数核对继续用 plan.cross_check。
