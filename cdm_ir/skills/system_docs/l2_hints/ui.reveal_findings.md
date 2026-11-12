# when_to_use
记录问题后，或用户要“在图上标出来 / 看这张图的问题”时调用。给 finding_ids（≤20 条，来自 review.findings.record / review.findings.list）或 drawing_id（显示该图全部 open 问题），二者至少一个；可选 focus_finding_id、overlay_mode（replace 默认 / append）。界面切到该图、按严重度画框并缩放到问题位置。display_state=blocked 且 reason_code=frontend_not_connected 时转述“界面未连接，问题已在库中”。独占执行。全部问题记完后，最后一次上图：审查的是某个构件或某类构件（如筏板、某编号柱）时，停在该构件的配筋图或详图（图名含该构件或部位的那张），focus_finding_id 给该构件的那条问题；否则选问题最多的那张图。结果里的 other_sheets 列出其余有框的图和条数，不要停在框少的图上。

# do_not
不要传坐标或 handle：框由服务端从已记录证据算出。不要伪造 finding_id。不要用它记录或修改问题（用 review.findings.record）。只改界面，不改数据。答复用户时不列 finding_id（rf-…）：用图上标签（label，如“连墙件设置缺失”）和图号（如 03/12）指代问题，严重度写严重/高/中/低，不写 accepted/blocked/applied 等英文状态词。
