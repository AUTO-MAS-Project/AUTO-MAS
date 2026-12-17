# 代码布局样板

这份文档记录仓库当前的目录地图与就近样板，帮助新代码先找到合适的邻居。它不是硬性规范：没有对应的 lint 或 CI 门禁，也不要求为了“整齐”批量搬运历史文件。只有目录归属确实导致查找困难，或破坏了已有分层边界时，再顺手整理并同步引用。

## 目录分组：按功能就近聚合

目录分组采用 feature-first（按功能聚合）的通用思路，不另造层级模板。需要查阅原始表述时看这些业界常见参考：

- [Screaming Architecture](https://blog.cleancoder.com/uncle-bob/2011/09/30/Screaming-Architecture.html)：目录首先说明系统有哪些功能，而不是只有框架或技术层次。
- [Vertical Slice Architecture](https://www.jimmybogard.com/vertical-slice-architecture/)：围绕完整的功能切片组织代码，避免小功能在 controller / service / repository 各层之间来回跳转。
- [Locality of Behaviour](https://htmx.org/essays/locality-of-behaviour/)：一个功能的行为、样式、测试和辅助逻辑尽量放在同一处，读一个目录就能理解。
- [Bulletproof React — Project Structure](https://github.com/alan2207/bulletproof-react/blob/master/docs/project-structure.md)：功能代码按 feature 收口，跨 feature 共享才提升到公共目录；这里只借用 feature-first 思路，不照搬它的 React 文件清单。

对本仓库只保留三条简单规则：

1. 一个功能的入口、私有组件、composable、样式和测试放在同一功能目录内；内部结构按实际规模决定，文件少就平铺，规模大了再分子功能或内部目录，不机械照搬分层模板。
2. 只有被两个及以上功能实际复用的代码才提升到共享目录；不为“以后可能用”提前建全局抽象或 `common` / `utils` / `misc` 桶。
3. 层级保持浅：小功能一个文件或一个目录即可，确有必要才增加子目录，不提前预留空层。

已有平台边界不属于多余的“企业级分层”，保留现状：后端 `app/services/common/`、`app/tools/common/`、`app/utils/common/` 是跨平台共享实现与分派机制，前端 `components/ui/` 与 `components/blocks/` 是插件宿主的技术边界。下面的表格是当前目录地图，不是要求继续新建更多层的模板。

## 后端目录地图

| 目录 | 放什么 | 边界 / 说明 |
| --- | --- | --- |
| `app/api/` | HTTP 路由、端点私有模型与异常转换 | 保持薄适配；共享契约放 `app/models/schema.py` |
| `app/config/` | 配置框架机制与契约派生 | `app/core/config/` 负责应用启动、写入、备份与升级 |
| `app/core/` | 应用生命周期与运行编排 | 子域如 `community/`、`notify/`、`desktop_session/`、`plugin/`、`ws/` |
| `app/models/` | 数据模型与配置声明 | 配置类模型集中在 `app/models/config/` |
| `app/plugin/` | 插件宿主运行时与基础类型 | 运行时细节留在 `runtime/` 等内部目录 |
| `app/services/` | 跨平台业务服务 | `common/` 是共享实现，`windows/` 等是平台覆盖，`contracts/` 是接口契约 |
| `app/task/` | 任务、运行树与调度运行时 | 按任务族分目录，如 `general/`、`log_flow/` |
| `app/tools/` | 独立工具与外部平台交互 | 根包按平台选择实现；`common/` 放共享实现（`community/`、`ocr/` 等） |
| `app/utils/` | 只接收参数的通用工具 | 不依赖其他应用层；`common/` 跨平台，平台分支放 `windows/`、`linux/`、`macos/`、`posix/`、`unsupported/` |
| `scripts/` | 仓库维护与开发脚本 | Python 脚本用 `snake_case`；PowerShell 沿用动词-名词连字符命名（如 `dev-backend.ps1`，生态约定） |
| `tests/` | pytest 回归测试 | 按被测边界分目录（`api/`、`core/`、`models/`、`services/`、`platform/`、`task/`、`utils/`、`tools/`、`scripts/`），详见 `tests/AGENTS.md` |

`app/services/common/`、`app/tools/common/`、`app/utils/common/` 里的 `common` 表示跨平台共享实现。`app/services/__init__.py` 与 `app/tools/__init__.py` 负责按平台选择并懒加载；平台差异放 `windows/` 等兄弟目录。它不是无归属文件的回收桶。

后端就近样板：

- 小型业务服务：`app/services/common/custom_script/`（公共入口 `__init__.py` + 实现 `native.py`，Windows 覆盖放 `app/services/windows/`）。
- 任务域：`app/task/log_flow/`。
- 测试跟随被测边界：`tests/services/test_custom_script_dispatch.py`、`tests/scripts/test_dev_backend_runtime.py`；测试放置与维护要求见 `tests/AGENTS.md`。
- 维护脚本：`scripts/prepare_developer_backend.py`、`scripts/verify_dev_backend.py`。

## 前端目录地图

| 目录 | 放什么 | 约定示例 |
| --- | --- | --- |
| `frontend/src/views/` | 路由页面与页面级功能 | 多文件功能收进 lowerCamel 目录，路由入口放 `index.vue`（如 `views/home/index.vue`、`views/scripts/index.vue`、`views/initialization/index.vue`；保留原入口文件的如 `views/pluginCenter/PluginsView.vue`）；子功能目录用小写或 lowerCamel（如 `editView/script`、`editView/user`）；单文件叶子页可以继续是 `views/Logs.vue`；仅开发环境的页面统一放 `views/devtools/` |
| `frontend/src/components/` | 跨页面共享或按领域复用的组件 | 技术分层 `ui/`（通用 UI，不认 panel）、`blocks/`（认 panel）、`declarative/`、`app/`（宿主壳）；领域目录用 lowerCamel（如 `satellite/`、`satelliteClassic/`）；依赖保持 `views -> blocks -> ui` 单向 |
| `frontend/src/composables/` | 可复用组合式状态与动作 | `useXxx.ts` 或 lowerCamel 领域模块（如 `satelliteConfig.ts`），测试就近放 `*.test.ts` |
| `frontend/src/utils/` | 无组件状态的工具函数 | lowerCamel 文件名（如 `schedulerDebug.ts`），测试就近同目录 |
| `frontend/src/stores/`、`router/`、`services/` | 全局状态、路由、客户端服务 | 页面从 `views/` 懒加载，页面私有逻辑不放 `components/` |
| `frontend/electron/` | 主进程、preload、IPC 与主进程服务 | camelCase TS 文件，测试就近放 `*.test.ts` |
| `frontend/e2e/` | Playwright 端到端脚本 | 沿用场景化 kebab-case 的 `*.pw.ts` |
| `frontend/src/api/` | OpenAPI 生成客户端与模型 | 只由 `yarn openapi` 更新，不手改；模型名保留后端 schema 原貌 |

前端就近样板：

- 页面 + 组件 + composable + 测试同域：`frontend/src/views/queue/`、`frontend/src/views/initialization/`。
- 组件伴随模块：`frontend/src/components/satelliteClassic/`。
- 开发调试页集中：`frontend/src/views/devtools/`。
- `views/<feature>/index.vue` 是路由入口；SFC 文件本身保持 PascalCase（如 `QueueItemManager.vue`），非 SFC 的 TS 模块用 lowerCamel。

## 命名：直接查上游规范

文件名与标识符命名优先直接查阅语言 / 框架的官方规范，不在本仓库另抄一份完整速查表：

- Python 模块、包、类、函数和变量：[PEP 8 — Naming Conventions](https://peps.python.org/pep-0008/#naming-conventions)。Ruff 的 `pep8-naming`（`N` 规则族）是相应约定的自动检查实现，例如 [N999 invalid-module-name](https://docs.astral.sh/ruff/rules/invalid-module-name/)；它不替代查阅规范，也不必为了历史代码立刻启用全量 `N` 规则。
- Vue 单文件组件文件名：[Vue Style Guide — Single-file component filename casing](https://vuejs.org/style-guide/rules-strongly-recommended.html#single-file-component-filename-casing)。官方要求统一选择 PascalCase 或 kebab-case，本项目沿用 PascalCase。
- Vue composable 命名：[Vue — Composables: Naming](https://vuejs.org/guide/reusability/composables.html#naming)。函数用 `use` 开头的 camelCase。
- 代码标识符如需自动检查，可使用 [@typescript-eslint/naming-convention](https://typescript-eslint.io/rules/naming-convention/)；它针对标识符，不检查文件名。

上游没有统一规定的部分，按本仓库现有邻居风格处理，只保留必要的入口说明：

- `views/<feature>/index.vue` 是路由入口；开发环境页面集中在 `frontend/src/views/devtools/`。
- 非 SFC 的 TypeScript 模块与功能目录目前采用 lowerCamelCase；子目录和通用分组目录可用小写。
- Python 脚本沿用模块命名；PowerShell 脚本与 e2e `*.pw.ts` 保留各自生态的连字符命名。
- 生成代码、上游同步文件与资源目录保留生成器 / 上游命名，不为了大小写统一手工改文件名；需要调整时先改生成规则再重新生成。

新文件放哪里，先看最接近的职责目录和已有邻居。拿不准时保持现状并参考相邻实现，比新增一个 `common/`、`utils/` 或 `misc/` 桶更安全。
