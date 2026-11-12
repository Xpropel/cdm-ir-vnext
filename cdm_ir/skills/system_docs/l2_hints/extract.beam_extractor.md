# when_to_use
方案里的梁截面、梁顶/梁底标高、梁的位置要对图时调用。drawing_ids 传梁平面图（梁配筋图），传错时 next_hints 列出梁平面图。每跨一条；top_from 说明梁顶怎么得来（本层标高、注写高差或此跨注写），status 与 issues 说明哪里没读全。mark 精确筛（KL1 不含 KL10），同号梁在别的图上时照 next_hints 换图再调。每页默认 20、最多 40 条，按 next_hints 翻页。evidence 可原样写进 review.findings.record。配筋原文用 extract.pingfa_beam_mark。

# do_not
top_from 为“未解”或没读全的跨，不拿缺的值下结论，照实说原因。截面出处是梁表或同号梁时，不说成本跨原位注写。ui.selection.resolve 点中的编译期梁带不是梁的事实。不要编造 handles。
