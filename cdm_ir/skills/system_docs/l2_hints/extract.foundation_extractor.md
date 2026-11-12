# when_to_use
方案写到筏板、独立基础、集水坑、基础梁、柱底所在的基础顶面、楼梯或后浇带要对图时调用。drawing_ids：基础平面图出 raft / footing / sump / foundation_beam；柱底为“基础顶面”的柱平面图出 column_base；楼梯详图出 stair；板/梁平面图出 post_pour_strip；传的图上没有时 next_hints 列出各类所在的图。kind 只取一类，mark 按编号筛（column_base 也认基础编号），同类或同号在别的图上时照 next_hints 换图再调。每页默认 20、最多 40 条，按 next_hints 翻页。evidence（筏板可跨两张图）可原样写进 review.findings.record；from 与 *_from 说明数值出处。

# do_not
推算或取自说明默认值的数值，引用时写明出处，不说成图上注写。status 为未解或带 issues 的项，不拿缺的值下结论。warnings 点到的未写尺寸的坑不是“没有坑”。不要编造 handles。
