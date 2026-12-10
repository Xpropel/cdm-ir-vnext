# 贡献指南

感谢你有兴趣改进 CDM-IR vNext。本项目是「证据驱动的施工图智能编译运行时」，
核心约束是**任何结论都必须能回指到图纸上的证据**，因此代码改动同样要求可追溯。

## 开始之前

1. 先读 [`README.md`](README.md) 与 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)，理解 L0–L8 分层与信任边界。
2. 用 `python -m cdm_ir list --runnable` 看当前可执行单元，确认你要改的环节。
3. 大改动请先开 issue 对齐设计，避免在错误的层里实现。

## 环境

```bash
python -m pip install -r requirements.txt        # 或 pip install -e .
python -m unittest discover -s tests             # 全量冒烟
python desktop/dsh/scripts/export-capabilities-dump.py --check
```

桌面端：

```bash
bash tools/vendor_sync.sh                        # 还原 dsh vendor（不入仓）
node desktop/dsh/scripts/start-host.mjs
cd desktop && pnpm install && pnpm build
```

## 必须遵守的约束

- **证据优先**：新增字段/结论必须带 `artifact_fingerprint`、来源记录与引用，
  不得出现无法回指的"凭空结论"。语义层无法判定时降级为 `not_requested` /
  候选状态，**不允许伪造**。
- **信任边界**：Python 是能力清单的权威注册表；`desktop/dsh/fixtures/capabilities.dump.json`
  **禁止手改**，改动后必须重新生成并 `--check` 通过。
- **第三方代码只读**：`third_party/deepseek-harness/` 不得修改，定制一律放在 `desktop/dsh/`。
  `third_party/libredwg/` 是只读上游归档，不得就地打补丁。
- **不提交真实图纸与产物**：`outputs/`、`.runtime/`、真实 DWG、施工方案原文、
  未发表论文一律不入仓（见 `.gitignore` 与 [`THIRD_PARTY.md`](THIRD_PARTY.md)）。
- **不提交凭据**：密钥一律走环境变量或本机配置文件，仓库内只允许出现示例值。

## 提交前自检

```bash
python -m unittest discover -s tests                       # 必须全绿
python -m cdm_ir list --json > /dev/null                   # 清单可序列化
python desktop/dsh/scripts/export-capabilities-dump.py --check
cd desktop && pnpm typecheck                               # 改动桌面端时
```

## 提交信息

本项目沿用**单行、描述行为**的提交信息风格：讲清楚"改了什么行为、为什么"，
不写 `fix bug`、`update` 这类空话。例如：

```
Review tools: drawing evidence filters by sheet number, so '06/33' no longer comes back empty
```

一次提交聚焦一件事；跨层的改动请在正文补充各层影响。

## 分支与 PR

- 从 `main` 切出，分支名用 `feat/…`、`fix/…`、`docs/…`。
- PR 描述写清楚：改动动机、触及的层、验证方式（哪条命令、多少用例通过）。
- CI 必须绿；涉及产物结构变化的，附上新旧 schema 差异。
- 破坏性改动需要先开 issue 讨论。

## 报告问题

- 缺陷请用 issue 模板，附最小复现与 `python -m cdm_ir list --json` 的相关片段。
- 安全问题请**不要**开公开 issue，按 [`SECURITY.md`](SECURITY.md) 私下报告。

## 许可证

提交代码即表示你同意以本仓库的 MIT 许可证授权你的贡献。请勿提交你无权授权的
第三方代码或数据。
