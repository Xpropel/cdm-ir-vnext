# when_to_use
用户明确要求核对/校核/比对方案与图纸一致性时，按 (构件号, 参数类型) 对账。一轮看总量与 P0/P1；其余只给 finding_id。接着 ui.show_plan_check。参数为 0 时不做对账，改走审查流程（plan.search / plan.read → 图纸证据 → review.findings.record）。只问方案写了多少、两侧分别怎么说、或只问图面不要调用。drawing_ids 必填（写 ui.catalog.sheets 的 drawing_id，标题栏图号也认，每次最多 5 张）：按方案参数涉及的构件挑对应的平面、配筋或详图，只用这几张图的图纸事实对账；所给图之外还有相关内容时，warnings 里一句话说明另有多少条、在哪些图，需要时照 next_hints 给出的同参换图调用再查。四态：consistent / deviation / missing_in_drawing / missing_in_plan。混凝土用 concrete_grade。

# do_not
不要把偏差说成已一致或基本一致；资料不足占多数只说无法判定。不要发明图纸侧数值；图缺报 missing_in_drawing；方案值不得当图纸截面。不要分页空转。不要用 bash/文件系统翻工具溢出文件。
