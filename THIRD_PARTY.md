# 第三方组件与许可证

本仓库自身代码以 [MIT](LICENSE) 发布。下表列出的第三方组件按各自许可证使用，
**不受 MIT 约束**。分发二进制、做商业集成或改变链接/调用方式前，请按下表逐项复核。

## 随仓库分发的第三方源码

| 组件 | 版本 / 钉扎 | 许可证 | 位置 | 与本项目的关系 |
| --- | --- | --- | --- | --- |
| GNU LibreDWG | `e405fcff2eaf`，见 `third_party/libredwg/UPSTREAM.lock.json` | **GPL-3.0-or-later** | `third_party/libredwg/upstream/libredwg-e405fcff2eaf.tar.gz` | 提供 DWG 二进制解码（`dwg2json`）。以**独立进程**方式调用（`libredwg_parser` 通过 `subprocess` 启动外部解释器），不与本项目代码链接。上游源码以只读归档隔离保存，本项目不修改它。 |
| jsmn | `85695f3d5903` | MIT | `third_party/libredwg/upstream/jsmn-85695f3d5903.tar.gz` | LibreDWG 的 JSON 词法依赖，随上游归档一并分发。 |

LibreDWG 的完整许可证文本见 `third_party/libredwg/COPYING`，依赖说明见
`third_party/libredwg/THIRD_PARTY.md`。若你重新分发本仓库或基于它构建的产物，
需同时满足 GPL-3.0-or-later 的源码可得性要求。

## 不随仓库分发、需自行还原的组件

| 组件 | 许可证 | 还原方式 |
| --- | --- | --- |
| DeepSeek Harness（`third_party/deepseek-harness/`，桌面端宿主） | 见其 vendor 树内 `LICENSE` | `bash tools/vendor_sync.sh`；钉扎记录见 `third_party/deepseek-harness.vendor.json`。上游为 <https://github.com/deepseek-ai/deepseek-harness>。 |
| YOLO 权重与 `ultralytics` 推理环境（drawing-gate） | 由使用者自行引入，需自行确认 Ultralytics 的 AGPL-3.0 等条款 | 通过 `CDM_IR_YOLO_WEIGHTS` / `CDM_IR_YOLO_PYTHON` 或 `.drawing-gate.json` 注入，不进仓库。 |

## Python 运行时依赖

| 包 | 用途 | 许可证 |
| --- | --- | --- |
| `jsonschema` | Schema 校验 | MIT |
| `ezdxf` | DXF 读写 | MIT |
| `lxml` | XML 解析 | BSD-3-Clause |
| `matplotlib` | 2D 出图 | Matplotlib License（PSF 派生，BSD 兼容） |
| `Pillow` | 图像处理 | MIT-CMU / HPND |
| `python-docx` | 施工方案 docx 解析 | MIT |
| `pypdf` | PDF 处理 | BSD-3-Clause |

## Node 依赖（`desktop/`）

运行期：`react`、`react-dom`、`mdast-util-*`、`micromark-*`（均 MIT）。
开发期：`electron`（MIT）、`vite`（MIT）、`typescript`（Apache-2.0）、
`@vitejs/plugin-react`（MIT）。完整依赖树见 `desktop/pnpm-lock.yaml`。

## 不随仓库分发的内容

真实 DWG 图纸、解析结果、`outputs/`、评测运行产物、施工方案原文、未发表论文与
竞赛汇报材料均**不在本仓库**中，也不在 MIT 授权范围内。README 中的示例命令需要
使用者自备合法授权的输入文件。
