# 前端测试指南

PR 验证记录与通用要求见[开发规范](https://doc.auto-mas.top/developer/getting-start/development-specifications.html#测试提交与维护规范)。本文件规定前端（含 Electron）提交与清理单测的目录归属和准入标准。

## 允许提交的前端测试

命中以下任一目录类别，且未触发下一节禁止项时，可以入库：

### 1. `frontend/electron/`

- **`preload` / IPC 权限**：子页面或远端页面拿不到哪些 API，IPC 信任边界校验。
- **文件安全**：路径越界、符号链接跟随、导出文件脱敏（凭据、Token、本机路径、日志）。
- **进程 / 窗口 / 升级生命周期**：退出与重启状态切换、多窗关闭与迟到回执匹配、升级备份、安装互斥、文件哈希校验、损坏配置拒写保原件。
- **Runtime 协议解析与依赖 / 撤包计算**（含发行字典校验）。

### 2. `frontend/src/plugin-host/`

- **插件对外契约**：`PluginUiMount`、`pluginControls`、`popupContainer`、`@auto-mas/blocks`、`Declarative*`、`composition`（`PanelRegistry` / `BlueprintRenderer`）的入参、保存、路径选择与混装渲染。
- **共享配置控件**：`widgets/` 中承载保存、校验或绑定的核心逻辑。

### 3. `frontend/src/platform/`

- **写队列与防覆盖**：`config/useSaveQueue`、`config/configUiSync` 等串行写、失败不卡死、切换目标不串写、并发请求去重、迟到结果不覆盖新状态。
- **连接与时间**：WS 连接/重连/轮询/快照对账、远程主机时区与时差换算、日志预览边界。
- **插件管理与任务运行态**：依赖冲突面板、失败分类、任务树投影与选项解析、设置草稿对比、全局词表静态审计。

### 4. `frontend/src/app/`、`frontend/src/shared/`、`frontend/scripts/`

- `app/`：路由安全边界与启动/恢复编排（防提前启动后端、在线批次冲突重算）。
- `shared/`：共享弹窗关闭保护、异步确认锁等公共交互原语。
- `scripts/`：开发 Runtime 校验和、OpenAPI 生成后处理。

### 5. `frontend/src/modules/`

默认优先测纯函数或 composable，且对应 PR 修复具体 Bug（PR 正文写明修复前现象与修复后结果）或守住迁移、脱敏、并发防重入、取消收尾逻辑。配置编辑器外壳（如 `scripts/configEditor/ConfigEditor.test.ts`）属于核心契约回归，允许保留组件挂载测试。

## 不允许提交的前端测试

1. **没调真代码**：`vi.mock` 掉被测目标模块本身，或手写假 router / 假 store / 假 model 自测。
2. **UI 外观与 DOM 结构**：断言 CSS 类名、颜色、宽高、间距、图标名、DOM 层级（含 `style.get`、`classList`）。
3. **静态文案与纯透传**：断言页面显示了哪句固定翻译文案（交给 `yarn audit:i18n`），或只断言“点击调用了 mock 函数且参数原样传入”。
4. **同分支重复堆叠参数**：同一等价分支无差异地堆多组输入。`0`、`false`、`null`、省略等语义不同的边界各自保留。
5. **读源码做正则断言**：用 `readFileSync` 匹配 `.ts` / `.vue` 源码文本（词表和边界检查脚本除外）。
6. **临时页面验收测试**：改表单、加按钮、调弹窗时在 `modules/` 下临时挂载 `.vue` 做的验收测试，只在 PR 正文记录命令和结果，提交前删除。

## 清理与淘汰已有单测

- **可以删除的情况**：对应功能或分支已移除、已被等价的新契约测试替代、或命中上面禁止项的测试。含核心契约但混入外观断言或重复参数的超大文件，保留核心契约用例并拆瘦。
- **不能删除的情况**：当前测试失败时先查明原因，不得靠删除或 `skip` 让 CI 通过；守着真实已修复 Bug 或安全边界的回归测试不要因“近期未被定向选测”而删除。
- **说明义务**：删除测试时在 PR 中列出文件、删除原因及覆盖变化（或替代保障），同步清理无引用夹具。

## E2E 与桌宠窗口测试

- **框架与配套包自检**：`yarn e2e:check` 验证框架隔离、历史与启动/停止契约；`yarn e2e:plugins:check` 在 SDK 分号和配套包准备完成后验证真实插件初始化，后者不属于框架 PR 门禁。
- **渲染层 E2E**：从 `frontend/` 先跑 `yarn e2e:check` 再跑 `yarn e2e`（可按需 `--grep '@queue|@scheduler|@history|@settings|@recovery'` 或 `--grep '@i18n|@webhook'`）。所有流程均开启页面未捕获异常与 Vue 全局错误检查；完整指南见 [docs/testing/e2e.md](../docs/testing/e2e.md)。
- **桌宠窗口 E2E**：在 Windows 图形会话下运行 `yarn e2e --grep '@mascot'`。流程会编译主进程、导入临时 v1 桌宠包并验证点击、拖拽、播放与资源释放（使用临时目录，不读取本机配置；测试期间勿手动拖动弹窗）。

## 常用验证命令

在 `frontend/` 下使用 PowerShell 7 执行：

```powershell
yarn test useSaveQueue       # 定向验证共享保存队列
yarn test                    # 单元测试（需限并发时加 --maxWorkers=4）
yarn lint --max-warnings 1   # 静态检查
yarn typecheck               # Vue 渲染层类型检查与依赖边界检查
```
