# when_to_use
审查方案“工程概况”（层数、层高、标高、建筑高度、面积、结构与基础形式、用途）时先调本能力，给 inbox_entry_id 和 drawing_ids（必填，每次最多 5 张，写 ui.catalog.sheets 的 drawing_id，标题栏图号也认）：挑结构设计总说明类图和标出楼层标高、建筑高度的图（立面、剖面或楼层平面），只用这几张图核对；所给图之外还有相关内容时，warnings 里一句话说明另有多少条、在哪些图，需要时把那些图传进来再查；层数、层高、标高的依据通常分散在多张图上，只给其中几张时得出的 drawing_conflict 先按 warnings 把列出的图传进来复核再记。概况不在标题含“概况/概述/简介”的章节里时用 section 指定。只读、不调模型，可与其他只读工具同轮并行。
每条声明一个结论：consistent（图纸写明且一致）不记问题；basis_undeclared（标高链能解释但图纸没写明计数或取值口径，或只对应局部）记 scope_mismatch，理由写“口径未声明”；not_checkable_from_structure（面积、用途等结构图纸没有对应事实）记 scope_mismatch，理由写“结构图无法核对”；conflict（图纸原文写明了不同的值，附原文与 handle）才记 drawing_conflict；needs_review 先读 evidence 与 plan.read 原文再定，仍拿不准记 needs_confirmation。
closure 是面积算术闭合：分项之和与总面积不符时记 plan_internal。
记录时把 to_record 每项的 finding 原样放进 review.findings.record 的 findings（标题、类别、严重程度、理由、plan_anchor、evidence 都已按结论填好），可一次记多条。
要追查某个标高的全部出处或某段高度怎么来，再调 extract.project_skeleton。

# do_not
不要把 basis_undeclared、not_checkable_from_structure 或 needs_review 升级成 drawing_conflict 或 high；按柱分段、按每个楼面标高计层得到不同层数时，是口径未声明，不是冲突。
不要把仅房间、构件或局部轴线范围的标高当整层楼面，不要用它们或相邻楼面标高之差当层高、地下层高。
标“图片转写·待核对”的声明只在理由里引用转写，quote 用 plan_anchor 给的正文；转写来的数不判冲突，需要时用 plan.read_images 看原图。
coverage 与 not_checked 列出没核对的内容（防水、耐火、装饰、单位工期等，立面剖面详图里的标高）；没核对不等于没有问题，也不等于图纸缺项。
