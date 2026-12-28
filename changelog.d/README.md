# 更新日志碎片指南

每个用户可见的 PR 在本目录下放**一个**碎片文件，用一句话概括给用户看的变化。已合并的碎片保留在分支上，只在「准备发版」时统一编译并删除。平时**不要手改** `CHANGELOG.md`、`res/version.json` 或任何版本号。

## 快速创建

```powershell
python scripts/changelog.py add fix scheduler "修复理智不足时被误记为本周已完成的问题"
# 生成 changelog.d/<分支名>.fix.md，内容：
#   project: scheduler
#   修复理智不足时被误记为本周已完成的问题
```

也可手动新建 `<PR 号或分支名>.<分类>.md`：
- **首行** `project: <模块键>`（必填；仅 `dev` 分类可省略，命令行写 `-`）。
- **正文**一行、**不超过 50 字**，不加 `- ` 前缀，不写模块名、PR 号与署名（入账时自动补全为 `【模块】做了什么 (#PR) by @作者`）。
- **可选头部**：`author: 甲, 乙`（覆盖署名，不读 `Co-authored-by`）、`highlight: true`（归入「本次亮点」）、`beta-only: true`（仅公测，转正时丢弃）。
- **勿改动他人碎片**（仅允许加减 `highlight:` / `beta-only:`）。

## 分类后缀与模块键

- **分类后缀**：`breaking` 破坏性变更、`feat` 新增、`change` 变更（拿不准优先用它）、`remove` 移除、`fix` 修复、`security` 安全、`dev` 开发流程（不进公告）。
- **模块键**（定义于 `scripts/changelog.py` 的 `PROJECTS`，公告按此排序；旧日志里的历史前缀按原文保留）：
  `home` 主页 · `scheduler` 调度 · `emulator` 模拟器 · `notify` 通知 · `tools` 工具 · `settings` 设置 · `update` 更新 · `runtime` Runtime · `adapter` 专项适配
- 归类不清时就近归属：文案/语言/帮助 → `settings`；虚拟显示器/社区/日志 → `tools`；队列/计划/配置恢复 → `scheduler`；启动/初始化/依赖 → `runtime`；跨专项/适配层改动 → `adapter`。

## 写作要求

- **面向用户、写症状不写根因**：只写用户可观察的变化或现象，去掉类型名、接口路径、状态码等实现细节；一条 PR 只合并为一句话。
- **本周期新增功能的后续修补仅公测**：上一个正式版公告里没有的新功能，其后续所有修复、调整与补充修改均按仅公测处理——同一 beta 内不写碎片（PR 打 `skip-changelog`），跨 beta 标 `beta-only: true`。上一个正式版已有的功能正常写碎片。
- 纯文档、CI、测试或用户不可见的重构不写碎片，给 PR 打 `skip-changelog` 标签。

## CI 检查与自动标签

- **必填检查**：改动 `app/`、`frontend/src/`、`frontend/electron/` 或 `main.py` 的 PR 必须恰好新增一个有效碎片（或带 `skip-changelog`）；禁止普通 PR 修改 `CHANGELOG.md`、`res/version.json` 及各处版本号（维护者整理历史时用 `changelog-maintenance` 放行）。
- **自动标签**：PR 创建或更新时按碎片自动同步 `类型: ...` 与 `专项: ...` / `模块: ...` 标签，保留人工标签。

## 入账与发版流程

- **准备发版**：运行「准备发版」选 `beta` / `stable` / `patch`，生成 `Release vX.Y.Z` PR。版本号以 `res/version.json` 的 `version` 为准；如需手工改号，须同步改 `CHANGELOG.md` 标题再跑 `python scripts/changelog.py sync`。转正会合并同号 beta 段并丢弃 `（仅公测）` 条目。
- **首行 JSON 预算**：Release 正文首行 JSON 供客户端更新提示使用，上限 18,000 字符（Mirror 酱截断上限 20,000 字符），超限时从最老版本段或本段末尾熔断并在发版 PR 中预告；如需手工精简，改完 `CHANGELOG.md` 后执行 `python scripts/changelog.py sync` 同步。
