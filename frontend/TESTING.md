# 前端测试指南

## 为什么只留少数长期测试

测试本身也是要维护的代码。开发时写来确认功能能跑通、调样式或者验证某个组件能挂载起来的脚本，留进仓库后只会跟着页面改来改去变成负担，真正出事时还挡不住。所以长期入库的前端单测只看三件事：它防的是不是具体的严重问题（权限越界、凭据或路径泄露、数据损坏或丢改、退出和升级卡死、并发串写、时区算错、插件契约破损），`yarn typecheck`、`yarn audit:i18n`、`yarn lint` 和现有 E2E 是不是挡不住，以及它有没有走真实模块入口而不是把关键链路全 mock 掉。多步用户操作交给 Playwright E2E，PR 验证记录和通用规范见[开发规范](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#测试提交与维护规范)。

## 怎么落地

通过上面标准的长期测试，按负责的边界放到对应目录：

- `frontend/electron/`：`preload` 和 IPC 权限边界、路径越界与脱敏、退出重启和多窗关闭、升级回滚、Runtime 协议及依赖与撤包计算。
- `frontend/src/host/`、`components/blocks/`、`components/declarative/`：插件对外契约（`PluginUiMount`、`pluginControls`、`popupContainer`、`@auto-mas/blocks`、`Declarative*`），以及 `blocks/internal/` 里的保存和校验核心逻辑。
- `frontend/src/composables/`、`services/`：`useSaveQueue` 和 `configUiSync` 的串行写与防覆盖、WebSocket 连接重连和快照对账、远程主机时区换算、日志预览越界保护、插件冲突与失败分类、任务树投影。
- `frontend/src/router/`、`components/ui/`、`scripts/`：路由安全边界、启动和恢复编排、共享弹窗关闭保护与确认锁、Runtime 校验和与 OpenAPI 后处理。

E2E 和常用命令（`frontend/` 下 PowerShell 7）：

- 框架自检跑 `yarn e2e:check`（覆盖隔离、历史种子和启停契约）；插件初始化自检在配套 wheel 备好后跑 `yarn e2e:plugins:check`。
- 渲染层 E2E 跑 `yarn e2e`，按需加 `--grep '@queue|@scheduler|@history|@settings|@recovery'`；桌宠窗口 E2E 跑 `yarn e2e --grep '@mascot'`。完整说明见 [docs/testing/e2e.md](../docs/testing/e2e.md)。
- 单测与检查跑 `yarn test useSaveQueue`、`yarn test --maxWorkers=4`、`yarn lint --max-warnings 1`、`yarn typecheck`。

## 反模式和特例

以下几类测试不入库，遇到存量可以直接删或合并：

- 用来证明某次改动能跑通的一次性脚本，或在 `views/` 下为改表单、加按钮、调弹窗临时写的 `.vue` 挂载测试。这类验证在 PR 正文贴命令和结果就行，提交前删掉。
- 把被测目标本身 `vi.mock` 掉，或者手写假 router、假 store、假 model 只断言函数被调用。
- 断言 CSS 类名、颜色、尺寸、图标、DOM 层级或固定译文（译文交给 `yarn audit:i18n`）。
- 在同一等价分支上反复堆多组相似输入。`0`、`false`、`null` 和省略这种语义不同的边界需要各自保留。
- 用 `readFileSync` 读 `.ts` / `.vue` 源码做正则断言（词表检查脚本除外）。

退役和合并存量测试时，如果对应功能已经删掉，或者测试已经被静态检查和 E2E 替代，直接删掉并清掉没人再引用的夹具；同一个边界散着好几个等价小文件时，合并成一个代表性测试；还在守核心契约但混了不少噪音的大文件，去掉噪音保留核心用例。改动时在 PR 说明里列清楚文件名、原因和覆盖变化。

有几个特例不能一刀切：

- `frontend/src/views/` 默认不放单测，只留两种例外：真实已修复 Bug 的纯逻辑回归（在 PR 里写清修复前错成什么），以及宿主核心配置编辑器外壳（如 `configEditor/ConfigEditor.test.ts`）的契约回归。
- 当前 CI 跑红的测试不要直接删，也不要靠 `skip` 躲过去，先查明原因。
- 仍然符合前面标准的回归测试不要因为近期没人单独选测它就删掉，CI 每次还是会跑。
