# when_to_use
核对图纸上点名构件的参数方案写没写、写得对不对时调用（审查流程第 4 步）。先用 extract.slab_extractor（result_kind: instances）或 extract.column_extractor 取构件，把返回的 fact_ref（最多 4 个）连同方案的 inbox_entry_id 传入；也可只给 mark（如 KZ-1）加 drawing_ids（必填，1～5 张，图号如 03/12 也认），取这几张图上提取器已写入 Ground 的同号构件，Ground 里还没有时先调提取器；同号构件在别的图上也有时 warnings 会说在哪些图，next_hints 给出同号换图的调用（args 已填好 drawing_ids），照它再调。编号板查板厚、板底标高、强度、抗渗、垫层强度与厚度、所在区域与轴范围；柱查截面、标高段、强度（取图纸强度说明里标高段覆盖该柱的那条）。每项的 evidence 可直接照抄进 review.findings.record（图号、fact_ref、handle）；plan 列出方案里的说法（said 取值、object 对象词、tie 绑定方式、quote 与 section_path，来自图片转写的标“图片转写·待核对”和图片位置）。
- not_mentioned：正文和已转写的图片里都没写，每项记“方案未写”（missing_in_plan）；note 提到图片未转写或转写未开启的，照 review.findings.record 的图片规则记。
- stated_same：方案点到本构件或同类构件（如“筏板”“垫层”）而取值相同，不记。
- plan_scope_unbound：取值相同但方案只写泛称（“基础”“地下构件”“±0.000以下”），作用域未绑定到本构件；记口径未声明（scope_mismatch），答复里不要说“一致”，也不当作方案已写明该构件。
- stated_different：方案点到本构件或同类构件而取值不同；先用 plan.read 读原文、确认同一对象再记冲突。
- needs_review：图纸本身有两种说法、方案对本构件有不同写法，或只有泛称、混写（某标高以下的取值只用于另一部位之类）的取值与图纸不同；按 note 读原文判断，不直接记冲突。
derived 列出的推算值（如由板底标高加板厚推出的板面标高）不单独记缺项。只读，可同轮并行。
本工具只核板和柱：独立基础、集水坑、基础梁、柱下基础顶面、楼梯、后浇带用 extract.foundation_extractor，梁截面与梁顶标高用 extract.beam_extractor 取图纸值，再与 plan.read 原文自行比对。

# do_not
不要编造 fact_ref，不要用 plan.cross_check 代替逐项核对；对象或标高段对不上的方案说法本工具已不计入，不要拿别的构件、别的标高段的取值硬比。转写内容写进 reason 并标“图片转写·待核对”和图片位置，plan_anchor.quote 仍抄方案正文（可用 plan_mentions 里点到该构件的原句）。复述时用中文说清参数与取值，不照抄 verdict、tie 等字段名或英文。
