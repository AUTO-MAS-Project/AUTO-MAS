---
name: mas-host-frontend
description: "Use for changes to host Vue or Electron UI, startup preflight, update handoff, plugin batch orchestration, routing, API composables, queued saves, the shared plugin panel bridge, or anonymous analytics. Skip read-only walkthroughs, adapter-owned panels, and community-specific logic."
---

# 宿主前端与遥测

## 分层与目录纪律

- 插件前端唯一规范是 [插件前端架构](../../../docs/plugin/frontend-architecture.md)。与 `docs/plugin/ui.md` 或本技能冲突时以架构文为准。
- 主仓库插件相关前端按架构文 §5.5 分层：`frontend/src/plugin-panel/`（挂载、`panel`、`usePanel`、`blocks/`、`declarative/` 及共享服务）、`frontend/src/shared/ui/`（`@auto-mas/ui`，不认 `panel`）、`frontend/src/app/`（只属于宿主壳与组合根）、`frontend/src/modules/scripts/configEditor/` 与 `frontend/src/modules/plugin-center/`（完整目录分层见 [frontend/ARCHITECTURE.md](../../../frontend/ARCHITECTURE.md)）。
- 依赖方向保持单向：`app/` → `modules/` → `plugin-panel/` → `core/` → `shared/`（由 `vp run typecheck` 运行 `frontend/scripts/check-boundaries.mjs` 检查）；禁止在 `shared/`、`core/`、`plugin-panel/` 中新增反向导入 `modules/` 或 `app/` 的代码，禁止在主仓库前端写入专项插件静态页面或专项特判。
- 给 `@auto-mas/ui`、`@auto-mas/blocks` 或 `PluginPanelContext` 新增导出/能力时，必须同步更新 `frontend/src/plugin-panel/installHostRuntime.ts` 与标准类型真源 `docs/plugin/panel-sdk.d.ts`。不要借机改 `saveConfig` 签名。宿主已注入 `host` 键，供 `@auto-mas/host` 导出 `usePanel`。不要把 `@auto-mas/host` 仅仅理解成 ui+blocks 的总称。
- `createCustomControl` 是可选接口，不与 ui/blocks 并列成第三层，不是地基。
- 动态配置仅为宿主配置基类已声明的字段提供语义兜底。专项扩展字段的控件、约束、显隐与可编辑性读取后端 UI 声明，文案、选项译文、单位和零值说明读取插件 i18n；不要按字段名补业务语义。既定账号布局槽位和前后置脚本分组只负责位置，不补造控件类型或禁用规则。

## 视觉改动

- 改布局、组件层级、交互外观或主题前，用 Playwright 渲染概念图并交用户确认。宿主无法启动时可渲染独立概念页。仍然无法截图时报告障碍，视觉部分待截图和确认后实施，继续可独立完成的工作。
- 复用 `frontend/src/shared/ui/` 和 Ant Design Vue（如 `AppPage`、`PageHeader`、`SectionCard`、`PipelineRow`、`SettingRow`、`StateView`）。窄布局长标签可用 `SettingRow` 的 stacked 模式。
- 复用 `AppModal`、`useConfirm`。普通弹层保留 Electron 标题栏和窗控可点击，低视口只保留一个纵向滚动容器。提交失败保留输入，图标按钮提供可访问名称。
- 宿主以 `html.dark` 和主题 token 为准。用应用主题开关检查明暗、低窗口及受影响状态，见 [CSS 审计](references/css-variable-audit.md)。
- 新建及原本不超过 500 行的 Vue 文件保持不超过 500 行。已有超限组件局部修复保持不增长，扩展时抽出受影响职责并缩短原文件。

## 请求、导航与保存

- 路径导航使用 `frontend/src/app/router/index.ts` 的 `navigateTo`。共享服务端读取复用 Vue Query，参考 `frontend/src/core/games/useGamesApi.ts` 与 `frontend/src/core/services/queryClient.ts`。Pinia 持有共享客户端状态，localStorage 只存小型非敏感偏好。
- 即时保存复用 `frontend/src/modules/scripts/useScriptSaveMutation.ts` 等现有队列，绑定原目标和字段快照，失败保留编辑状态，切换目标及离页处理未完成的写入。
- API 错误处理参考 `frontend/src/modules/tools/public/useFluxdownInstallApi.ts`，分别处理传输异常与业务失败。托管维护使用 `frontend/src/core/tasks/useTaskApi.ts` 的 `requestUserUpdateStart`。
- 宿主使用生成客户端。配置只走 `panel`，保存只走 `useSaveQueue`。带构建链的插件统一写 `const panel = usePanel(props.panel)`（从 `@auto-mas/host` 导入），同一写入口仍是 `saveConfig`；宿主注入的 `panel.saveConfig` 不能成为绕过队列的第二条路。私有业务接口走 `panel.request`。挂载细节见 [ui.md](../../../docs/plugin/ui.md)，口径以 [架构文](../../../docs/plugin/frontend-architecture.md) 为准。

## 启动预检与更新交接

- 从 `frontend/electron/services/` 的 `startupHandoff.ts`、`startupCandidate.ts` 追踪原操作。先比较安装版本与上次成功初始化版本，阻止回退。首次启动取完整预置清单。整包交接沿用原升级起点，无有效记录时合并上次成功版本之后至当前版本的补装要求。元数据或撤包查询未完成时提供重试，不能按依赖无解处理。
- 无后端修复页只允许临时移出可选包，保留登记、启用意图、配置和资源。在线正式卸载走 `pluginBatchService.ts`，预览生命周期和清理范围并取得授权。市场将环境缺失项按未安装展示，操作原登记时提示手动补装，禁止静默补回。
- 分开记录主动选择和允许连带移除的范围。先保留依赖者求解。确认前返回 `unsolvable` 时，每次只调整一个有冲突证据且获准的直接依赖者再求解。已求得的目标锁仍包含待移除包时，返回 `UNINSTALL_BLOCKED`，由用户改选后重新预览。保护必需项和明确要求安装、升级的插件。分列实际移除、保留和仅暂停项。基线、锁、计划或清理对象变化须重新预览和确认。
- `fullUpgrade.ts` 只接受更高版本。下载、候选准备和任务收尾都成功后保存交接，确认 `update_restart`、进程树退出及安装包完整性后再启动安装程序。`onlineHotUpdate.ts` 按实际暂存提交核对完整 SDK，变化时中止热更并提示整包升级，相同则立即准备，下次启动再换入。两条路径均保留启用意图，按进程退出处理，不调用插件重载或卸载钩子。
- 按操作编号核对主记录、生命周期回执及实际环境。启动接管先停稳后备份，在线批次保留[拆卸前备份](../mas-host-config-api/SKILL.md#插件登记变更与恢复)。回执不明先查询，禁止重复执行钩子。换入前复查候选撤包状态，回退前检查旧包，数据还原后再按原登记复查。未确认安全时禁止换回或启动。
- 提交前失败时，整包升级保留新版主程序和 SDK，恢复同批数据后重新求解。热更恢复原源码、匹配的环境和数据，跳过失败提交。临时移出沿用原操作策略，单独移出按普通环境变更恢复。业务就绪后先记成功环境和待放行状态，再清理、[恢复接单](../mas-task-dispatch/SKILL.md#更新期间的任务处理)。已提交后仅续做放行和清理。核对操作编号、版本和环境摘要，不回退已提交环境。

## 匿名遥测

- 用户可见流程变化时先查 `frontend/electron/services/analyticsCoverage.md`，由掌握结果的一方记录一次，保留受理、完成、未知等真实语义。FluxDown 安装和 `requestUserUpdateStart` 返回任务标识仅表示受理。
- 复用 composable 或主进程观察点，关联标识留在本机。属性经 `frontend/electron/services/analyticsPolicy.ts` 的词表与白名单校验。ID、凭据、路径、任意文本和原始日志不上传。
- 修改事件时核对接线、结果、策略及覆盖台账。通过业务入口验证实际触发与去重。
