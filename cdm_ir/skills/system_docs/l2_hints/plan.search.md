# when_to_use
按中文原词、数值或构件号检索施工方案（须 quote）。先查抽出的参数（match=param），再查方案正文（match=body：正文段落、表格行、标题的逐字原文，与 plan.read 同源）。「方案里写了什么/写多少」「方案和图纸分别怎么说」走本工具（图纸侧另走 extract.*），不是一致性核对。答复引用 hit.quote 与 section_path；body 命中另给 section 和 paragraph_id，可原样填 plan_anchor。构件号放 member_id，按编号边界匹配（BPB01 也认 BPB-1、bpb01，不认 BPB010）；text 按连续原文匹配（忽略空格、大小写、全半角），不看编号边界。同时给 member_id 和 text 时是“或”：每条命中的 matched_by 标明是构件号还是原文匹配上的，摘要分开计数。空格或逗号、顿号分开的多个词整句搜不到时，改为同段同时含各词（data.body_match=all_terms）；hit.outside_quote 列出同段命中、但不在 quote 里的词，要引用它们先用 plan.read 读该段。param_type 只筛参数命中。limit 最多 20（传更大值按 20 返回）。只读可同轮并行。
hit.images_after=true：该段后紧跟还没有转写的嵌入图片或 Word 图形（如“详见下表”的表是图片），data.reading_coverage.images 列出图片位置。开启方案图片转写后还查已存的图片转写（match=image_transcript，带 image_id、place 和 label“图片转写·待核对”）：它是模型读图结果，不是方案原文，引用时注明“图片转写·待核对”和 image_id，不得说已核对。Word 图形（文本框、示意图）里的文字也查（match=figure_text，带 figure_id，label“图形内文本框文字”）：是方案原文，但图形本身未读，引用时注明出自 Word 图形。摘要写「查过参数和正文，方案中没有「X」」才可答方案未写；写「方案文字中没有「X」」并提图片未转写或图形未读时，答“方案文字未写，图片或图形内容未核对”；摘要说正文未检索或未读全时不得说方案未写。空命中可换更短的同义词再搜一次。

# do_not
不要把 body 命中当成抽出的参数或图纸事实；matched_by 不含 member_id 的命中不得说成方案写到了该构件；不要因参数为 0 就说方案未写；不要就近猜号；不要把 empty 当成可以编造或补全方案内容；图纸参数先走提取器；比对一致性才用 plan.cross_check。
