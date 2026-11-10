# 图面分区：YOLO 闸门

临摹 PNG（与 `--underlay-only` 同一套，含页眉字）上跑 YOLO。对比度已在 PNG 上按 `DEFAULT_UNDERLAY_CONTRAST`（1.5）做过，推理客户端不得再叠一层。

| 类 | 角色 |
|---|---|
| 主体 | 平面主图 |
| 表格 | 表 |
| 说明 | 附注/说明块 |
| 图签 | 图标栏 |
| 详图 | 节点/大样 |

推理运行时在 `cdm_ir.runtime.drawing_gate`，权重与解释器不打进编译器包：用 `CDM_IR_YOLO_WEIGHTS` / `CDM_IR_YOLO_PYTHON` / `CDM_IR_YOLO_IMGSZ` / `CDM_IR_YOLO_CONF`，或 `CDM_IR_YOLO_CONFIG`，或编译器根 `.drawing-gate.json` / `~/.config/cdm-ir/drawing-gate.json`。默认 `imgsz=1260`、`conf=0.8`。打包时排除 YOLO 训练仓库，不要 vendoring `/Users/.../yolo`。

像素框（PNG 左上）落到图框归一纸面毫米（左下）。YOLO 只钉位置：不赋构件身份，不就近绑字，不裁框。表格落在说明里则两框都留，`inside` 只记几何包含。

图名含说明/清单/目录不再空页；那条闸门仍给标注提取器。图例仍由页角样品命名，不在这里把「图例」标题扩成框。

热岛 / leftover 切框已删；区域提取器就是 YOLO drawing-gate。
