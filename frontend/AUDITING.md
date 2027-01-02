# 前端本地治理工具

在 `frontend/` 下使用 `vp` 运行（先执行 `vp install --frozen-lockfile`）。下列命令用于本地定位冗余与重复代码候选，**不是 CI 门槛，也不会自动删除文件**。

```powershell
New-Item -ItemType Directory -Force ../.dev/frontend-governance

vp run audit:unused
vp run audit:unused --reporter json > ../.dev/frontend-governance/knip.json
vp run audit:duplicates
```

原始报告保存在 Git 忽略的 `.dev/frontend-governance/` 中，不提交入库。

## 1. 未使用代码扫描（Knip）

- 配置文件 `knip.json` 已声明主应用/桌宠/桌宠菜单入口、Electron 主进程与 preload、构建脚本、测试与 `*.typecheck.ts` 契约入口；生成 API 参与引用解析但不报未使用导出。
- 发现候选时 Knip 返回退出码 `1` 属正常报告行为。清理前须逐条核对动态入口、扩展公开出口（如 MaaFW `pageKit`）、打包器隐式加载与类型契约入口；`pwsh` / `tasklist` 为系统命令，非缺失依赖。

## 2. 重复片段扫描（jscpd）

- 配置文件 `.jscpd.json` 以 `mild` 模式扫描手写 `src/` 与 `electron/`（阈值 ≥ 5 行且 ≥ 70 token），排除生成 API、词表、声明与单测。
- Vue SFC 的 script / template / style 分别统计，不可直接将各格式行数相加当作文件总行数；结合业务边界判断是否抽离复用，避免为相似 UI 强行耦合。

参考：[Knip 配置文档](https://knip.dev/guides/configuring-project-files) · [jscpd 文档](https://github.com/kucherenko/jscpd)

## 治理后验证

常规前端检查中，`scripts/ci_checks.py check` 会在根目录自动串联 `ELECTRON-BUILD-MAIN`、`VUE-TYPECHECK`、`FRONTEND-TEST`、`I18N-AUDIT` 与 `E2E-HARNESS`；Lint 与格式检查可在 `frontend/` 下单独运行 `vp check`（或 `vp lint`、`vp fmt --check`）。一次性探针规则同 [TESTING.md](TESTING.md)。

`vp run audit:i18n --check` 只检查宿主。`vp run audit:i18n:plugins --check` 额外读取已准备的配套 wheel，见[配套验收](../docs/plugin/testing-and-release.md)。
