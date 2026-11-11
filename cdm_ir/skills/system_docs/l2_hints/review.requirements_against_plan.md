# when_to_use
审查流程第 3 步（图纸→方案）里，review.drawing_evidence_for_plan 每翻完一个属性组，用本工具按对应的图纸要求类别对齐一次；没有属性组的类别也用它查。topic 取：concrete_grade（混凝土强度与抗渗）、concrete_cover（保护层，按构件类型与环境类别）、rebar_connection（钢筋连接方式与接头位置，按直径与构件）、lap_anchorage（搭接与锚固长度及其取值依据）、opening_reinforcement（洞口补强）、seismic_values（抗震等级及随之变化的取值，如箍筋加密区长度）、bar_supports（马凳、支架、梯子筋等支撑与定位筋绑到哪种构件）、rebar_grade（钢筋牌号）。审钢筋相关方案时八个主题都查，审混凝土相关方案至少查 concrete_grade 与 concrete_cover。图纸侧是候选池里该类要求（含总说明通则）连同适用范围（构件、环境类别、迎水面、部位、钢筋类别、直径、洞口尺寸或厚度、抗震等级、标高段），方案侧是正文、图形文本框和已存图片转写里的同类条文；按适用范围对齐后每项给 verdict、record_as、note，evidence（图号、fact_ref、handle）可直接照抄进 review.findings.record，plan 列出方案的说法（said、scope、quote、section_path，来自图片转写的标“图片转写·待核对”和图片位置）。
- stated_same：适用范围对得上、取值相同，不记。
- stated_different：范围对得上、双方都明确写了而取值不同；先用 plan.read 读 plan 里的原文、确认同一对象再记 drawing_conflict。
- plan_covers_subset：方案只写了要求的一部分（只写了其中某些构件，或保护层只写了某一环境类别、某一构件）；记 missing_in_plan，reason 写清方案写了哪部分、缺哪部分。
- plan_scope_unbound：方案写了同样的取值，但没说用于哪类构件或部位（如支撑只写间距、不说用在哪种构件）；记 scope_mismatch（口径未声明）。
- not_mentioned：正文和已转写的图片里都没写；记 missing_in_plan，reason 写“方案未写”；note 提到图片未转写或转写未开启的，照 review.findings.record 的图片规则记 needs_confirmation。
- needs_review：图纸各处取值不一、方案两处写法不一、范围只部分重叠、分级体系或写法不同、一方为“宜/优先”；按 note 读原文判断，不直接记冲突。
带 basis 的项是由图纸写的抗震等级按规范表推出的取值（图纸没直接写这个数），evidence 引用图纸写抗震等级的那条，reason 写明推算依据。data.plan_only 是方案写了而已提取的图纸事实里未见的牌号，不等于图纸没有，看过图纸材料表再定。每页最多 12 项，next_offset 不为空就传 offset 翻完。只读，可同轮并行。

# do_not
不要用本工具代替 3) 的分组翻页或 4) 的点名构件核对；不要编造 fact_ref。适用范围对不上的方案说法本工具不计入，不要拿别的构件、别的环境类别或别的直径段的取值硬比；方案“设计未注明时……”一类默认做法不算与图纸明确取值冲突。转写内容写进 reason 并标“图片转写·待核对”和图片位置，plan_anchor.quote 仍抄方案正文。复述时用中文说清要求、取值和适用范围，不照抄 verdict、record_as、tie 等字段名或英文。
