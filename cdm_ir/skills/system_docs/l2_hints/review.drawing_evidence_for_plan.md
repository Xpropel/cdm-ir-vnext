# when_to_use
模型依据图纸解析结果审查技术方案时调用。只返回图纸侧结构化候选，支持 filters.offset / filters.limit（每页最多 50，传更大值按 50 返回）以及 property、object_class、drawing_number 过滤。完整审查应把 filters.offset 设为上页的 page.next_offset，分页到 next_offset 为 null；模型再与 plan.read 的原文自行比较。

# do_not
不得传入方案数值，不得按 confidence 丢弃图纸候选，不得把预分类当最终结论。低置信度、未决字段和同ID冲突候选都应作为证据质量信息交给模型。
