# when_to_use
按 fact_refs 读取图纸事实卡，或按 text 查询图纸事实。不给 fact_refs 时必须给 drawing_ids（写 ui.catalog.sheets 的 drawing_id，标题栏图号也认，每次最多 5 张），只查这几张图；所给图之外还有相关内容时，warnings 里一句话说明另有多少条、在哪些图，需要时照 next_hints 给出的同参换图调用再查。fact_refs 每次最多 50 个（超出只查前 50 个，其余分批再查）。按 text 查询时 limit 默认 20，最多 50（传更大值按 50 返回），不分页；要看其余结果请换更具体的 text。title 超过 200 字的卡片只保留前 199 字并标 title_clipped: true，不是完整原文；要逐字引用请用 ground.expand 按 fact_ref 取全文。

# do_not
不要编造 fact_ref；不要传 path。不要把标了 title_clipped 的 title 当原文引用。
