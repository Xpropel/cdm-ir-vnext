# when_to_use
需要 Ground 事实的完整原文时调用：卡片带 label / text / mark 全文（方案声明的 text 是声明原文），用于逐字引用图面注释，或补全 ground.query 中标了 title_clipped 的 title。fact_refs 每次最多 4 个（超出只展开前 4 个，其余分批再展开）；一条长注释全文可达数 KB，每次 4 个以内才能完整显示。

# do_not
不要编造 fact_ref；不要一次传入大批 fact_refs，超出上限的不会展开。
