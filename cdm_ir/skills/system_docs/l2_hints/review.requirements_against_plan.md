# when_to_use
调用前先用 ui.catalog.sheets 看图纸目录、ui.state.get 看用户当前在看的图，按问题挑相关的图写进 drawing_ids（必填，写目录里的 drawing_id，标题栏图号如 10/33 也认），每次最多 5 张，看更多图就分批调用；只返回这几张图的内容和它们明确引用的跨图内容（柱号对应的柱表行、取自说明的值）。
审查流程第 3 步（图纸→方案）里，review.drawing_evidence_for_plan 每翻完一个属性组，用本工具按对应的图纸要求类别对齐一次；没有属性组的类别也用它查。topic 取：concrete_grade（混凝土强度与抗渗）、waterproof_grade（防水等级，各部位及例外房间）、concrete_cover（保护层，按构件类型与环境类别）、rebar_connection（钢筋连接方式与接头位置，按直径与构件）、lap_anchorage（搭接与锚固长度及其取值依据）、opening_reinforcement（洞口补强）、seismic_values（抗震等级及随之变化的取值，如箍筋加密区长度）、bar_supports（马凳、支架、梯子筋等支撑与定位筋绑到哪种构件）、rebar_grade（钢筋牌号）。drawing_ids 按主题挑图：强度、抗渗、防水、保护层、钢筋牌号、连接锚固、抗震等级等通用要求看结构设计总说明类图（含地下室、危大专项设计说明），某类构件或部位的要求再加该构件的平面、配筋或详图；只汇总这几张图上的要求，图纸侧其余要求不出现，需要就换图分批调用。按方案类型把必查主题各调一遍：钢筋方案八个主题都查（至少 rebar_grade、rebar_connection、lap_anchorage、concrete_cover、bar_supports），混凝土方案至少查 concrete_grade（强度、抗渗、垫层）、waterproof_grade 与 concrete_cover。图纸侧是候选池里该类要求（含总说明通则）连同适用范围（构件、环境类别、迎水面、部位、钢筋类别、直径、洞口尺寸或厚度、抗震等级、标高段）：一句里几个子句各有范围的分成几项、各带自己的范围，跨行的续句（且……）并入上一行，部位图（图名点到某一部位）上的说明带该部位；牌号先认“仅……采用……”这类范围句，图纸只在符号约定或表注（Φ为……、fy=……）里出现的牌号不当要求。方案侧是正文、图形文本框和已存图片转写里的同类条文；按适用范围对齐后每项给 verdict、record_as、note，evidence（图号、fact_ref、handle）可直接照抄进 review.findings.record，plan 列出方案的说法（said、scope、quote、section_path，来自图片转写的标“图片转写·待核对”和图片位置）。
- stated_same：适用范围对得上、取值相同，且方案别处没有不同写法、没有另设条件，不记。
- stated_different：范围对得上、双方都明确写了而取值不同；方案规则在图纸某一直径段上做法相反（note 写“含图纸……段”），或方案专条与图纸不同而通则照抄图纸的，也是这一类；先用 plan.read 读 plan 里的原文、确认同一对象再记 drawing_conflict。
- plan_covers_subset：方案只写了要求的一部分（只写了其中某些构件，或保护层只写了某一环境类别、某一构件）；记 missing_in_plan，reason 写清方案写了哪部分、缺哪部分。
- plan_scope_unbound：方案写了这个取值（或同类牌号），但没说用于哪类构件或部位（支撑只写间距；牌号只在材料表或加工规定里；部位图的要求方案只写“基础”“地下室”没写到该部位），或图纸按条件分别取值（某几类房间或部位例外、按环境类别、迎水面、直径段分档）而方案只写一个笼统值、没区分这个条件，note 写明漏了哪个条件或例外；记 scope_mismatch（口径未声明），答复里不要说“一致”，也不要说方案牌号写错。
- not_mentioned：正文和已转写的图片里都没写；记 missing_in_plan，reason 写“方案未写”；note 提到图片未转写或转写未开启的，照 review.findings.record 的图片规则记 needs_confirmation。
- needs_review：图纸各处取值不一、方案几处写法不一（一处与图纸相同、另处写法或分级不同）、方案另设图纸没有的直径或厚度条件、方案“一律”而图纸只对某条件（取值相同）、范围只部分重叠、分级体系或写法不同、一方为“宜/优先”、图纸牌号只见于符号约定；按 note 读原文判断，不直接记冲突。
- check_applicability：要求只见于通用模板说明（危大工程专项设计说明一类，如幕墙、人工挖孔桩）；先确认本工程有此构件或工况，有才按 if_applicable 的 verdict 与 record_as 记，没有不记；不要直接记方案缺项或一致。
- not_applicable：图纸条件按已提取的构件事实或图纸抗震等级不成立（厚度大于某值的底板而已提取的底板都更薄，某抗震等级时的取值而本工程是另一等级）；不记，note 写了依据。
带 basis 的项是由图纸写的抗震等级按规范表推出的取值（图纸没直接写这个数），evidence 引用图纸写抗震等级的那条，reason 写明推算依据。data.plan_only 是方案写了而已提取的图纸事实里未见的牌号，不等于图纸没有，看过图纸材料表再定。每页最多 12 项，next_offset 不为空就传 offset 翻完。只读，可同轮并行。

# do_not
不要用本工具代替 3) 的分组翻页或 4) 的点名构件核对；不要编造 fact_ref。适用范围对不上的方案说法本工具不计入，不要拿别的构件、别的环境类别或别的直径段的取值硬比；方案“设计未注明时……”一类默认做法不算与图纸明确取值冲突。转写内容写进 reason 并标“图片转写·待核对”和图片位置，plan_anchor.quote 仍抄方案正文。复述时用中文说清要求、取值和适用范围，不照抄 verdict、record_as、tie 等字段名或英文。
