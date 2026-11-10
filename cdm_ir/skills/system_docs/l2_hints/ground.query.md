# when_to_use
按 fact_refs 读取 Ground 事实卡，或按 text 查询 Ground 事实。fact_refs 每次最多 50 个（超出只查前 50 个，其余分批再查）。按 text 查询时 limit 默认 20，最多 50（传更大值按 50 返回），不分页；要看其余结果请换更具体的 text。title 超过 200 字的卡片只保留前 199 字并标 title_clipped: true，不是完整原文；要逐字引用请用 ground.expand 按 fact_ref 取全文。

# do_not
不要编造 fact_ref；不要传 path。不要把标了 title_clipped 的 title 当原文引用。
