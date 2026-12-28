# 前端测试指南

前端验证按**长期价值**分两类处理：守住高损失故障、且现有静态检查与 E2E 挡不住的测试随实现入库；单次功能跑通、外观检查和 `views/` 临时 `.vue` 页面验收在 PR 正文记录命令与结果，提交前删除。多步用户交互优先写 Playwright E2E。

PR 验证记录与通用要求见[开发规范](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#测试提交与维护规范)。

## 入库三问（全部答“是”才允许长期入库）

1. **守的是具体高损失故障吗？** 改坏后会悄悄导致权限越界、凭据/路径泄露、数据损坏/丢改、退出/升级卡死、并发串写/覆盖、时区算错或插件契约破裂。单纯验证“功能能跑通”“页面能渲染”“分支有覆盖”一律答“否”。
2. **其他检查挡不住吗？** `yarn typecheck`、`yarn audit:i18n`、`yarn lint` 和已有 E2E 都挡不住，才需要单测。
3. **贴近真实边界吗？** 走真实模块入口和状态流转，不靠 mock 掉关键链路拼出“绿灯”；涉及多步用户操作的交互流程交给 E2E，不用单测假装验证了交互。

## 按目录归属（通过三问后放这里）

- **`frontend/electron/`**：`preload`/IPC 权限边界、路径越界与脱敏、退出/重启/多窗关闭与升级回滚生命周期、Runtime 协议与依赖/撤包计算。
- **`frontend/src/host/` 与 `components/blocks/`、`components/declarative/`**：插件对外契约（`PluginUiMount`、`pluginControls`、`popupContainer`、`@auto-mas/blocks`、`Declarative*`）、`blocks/internal/` 中的保存/校验核心逻辑。
- **`frontend/src/composables/` 与 `services/`**：`useSaveQueue` / `configUiSync` 串行写与防覆盖、WS 连接/重连/快照对账、远程主机时区换算、日志预览越界保护、插件冲突/失败分类、任务树投影。
- **`frontend/src/router/`、`components/ui/`、`scripts/`**：路由安全边界、启动/恢复编排、共享弹窗关闭保护与确认锁、Runtime 校验和与 OpenAPI 后处理。
- **`frontend/src/views/`**：默认不留单测。只收两类例外——① 真实已修复 Bug 的纯逻辑回归（PR 正文写清修复前错成什么）；② 宿主核心配置编辑器外壳（如 `configEditor/ConfigEditor.test.ts`）的契约回归。

## 直接拒收 / 淘汰（命中任意一条就不入库）

1. **单次功能跑通测试**：开发某个功能时写来证明“这次能跑通”的脚本，不守上面列的高损失故障。
2. **脱离真实交互的 mock 单测**：`vi.mock` 掉被测目标本身，或手写假 router / 假 store / 假 model 自测“调用了某个函数”。
3. **外观、DOM 与静态文案**：断言 CSS 类名、颜色、尺寸、图标、DOM 层级，或固定翻译文案（文案交给 `yarn audit:i18n`）。
4. **无差异重复堆输入**：同一等价分支反复塞多组相似输入（`0`、`false`、`null`、省略等语义不同的边界各自保留）。
5. **读源码做正则断言**：用 `readFileSync` 匹配 `.ts` / `.vue` 源码文本（词表检查脚本除外）。
6. **临时 `.vue` 页面验收测试**：在 `views/` 下为改表单、加按钮、调弹窗临时写的组件挂载测试，提交前删除。

## 退役与合并已有单测

- **直接删**：对应功能/分支已移除；属于单次跑通、纯外观或假 mock 测试；或已被 `typecheck` / `audit:i18n` / E2E 完全替代。
- **合并或瘦身**：同边界多个等价小文件合并为一个代表性测试；混入噪音但仍守核心契约的超大文件，删掉噪音保留核心用例。
- **不直接删**：当前 CI 跑红的测试（先查明原因，不得靠删或 `skip` 过关）；以及仍然通过“入库三问”的回归测试（即使近期没有人工单独选测它，CI 每次仍会运行它）。
- **PR 说明**：删除或合并测试时列出文件、命中条款与覆盖变化，顺手清理无引用夹具。

## E2E 与常用命令

- 框架自检：`yarn e2e:check`（隔离、历史种子与启停契约）；插件初始化自检：`yarn e2e:plugins:check`（配套 wheel 备好后运行）。
- 渲染层 E2E：`yarn e2e`（可加 `--grep '@queue|@scheduler|@history|@settings|@recovery'`）；桌宠窗口 E2E：`yarn e2e --grep '@mascot'`。完整指南见 [docs/testing/e2e.md](../docs/testing/e2e.md)。
- 单测与检查（`frontend/` 下 PowerShell 7）：`yarn test useSaveQueue`、`yarn test --maxWorkers=4`、`yarn lint --max-warnings 1`、`yarn typecheck`。
