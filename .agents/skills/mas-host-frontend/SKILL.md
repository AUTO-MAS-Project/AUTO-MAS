---
name: mas-host-frontend
description: "Use when changing host Vue or Electron UI, routing, API composables, queued saves, the shared native plugin host runtime, or anonymous analytics. Don't use for adapter-owned panel implementation, community-specific behavior, or verification-only work."
---

# 宿主前端与遥测

## 分层与目录纪律

- 主仓库插件相关前端严格按四层归位：`frontend/src/host/`（原生挂载运行时与 `PluginPanelContext`）、`frontend/src/components/ui/`（`@auto-mas/ui` 纯视觉/表单原语）、`frontend/src/components/blocks/`（`@auto-mas/blocks` 宿主标准业务块）、`frontend/src/views/configEditor/` 与 `frontend/src/views/pluginCenter/`。
- 依赖方向保持单向：`views/` → `components/blocks/` → `components/ui/`；禁止在 `components/`、`host/` 中新增反向导入 `views/` 的代码，禁止在主仓库前端写入专项插件静态页面或专项特判。
- 给 `@auto-mas/ui`、`@auto-mas/blocks` 或 `PluginPanelContext` 新增导出/能力时，必须同步更新 `frontend/src/host/installHostRuntime.ts` 与标准类型真源 `docs/plugin/panel-sdk.d.ts`。

## 视觉改动

- 改布局、组件层级、交互外观或主题前，用 Playwright 渲染概念图并交用户确认。宿主无法启动时可渲染独立概念页。仍然无法截图时报告障碍，视觉部分待截图和确认后实施，继续可独立完成的工作。
- 复用 `frontend/src/components/ui/` 和 Ant Design Vue（如 `AppPage`、`PageHeader`、`SectionCard`、`PipelineRow`、`SettingRow`、`StateView`）。窄布局长标签可用 `SettingRow` 的 stacked 模式。
- 复用 `AppModal`、`useConfirm`。普通弹层保留 Electron 标题栏和窗控可点击，低视口只保留一个纵向滚动容器。提交失败保留输入，图标按钮提供可访问名称。
- 宿主以 `html.dark` 和主题 token 为准。用应用主题开关检查明暗、低窗口及受影响状态，见 [CSS 审计](references/css-variable-audit.md)。
- 新建及原本不超过 500 行的 Vue 文件保持不超过 500 行。已有超限组件局部修复保持不增长，扩展时抽出受影响职责并缩短原文件。

## 请求、导航与保存

- 路径导航使用 `frontend/src/router/index.ts` 的 `navigateTo`。共享服务端读取复用 Vue Query，参考 `frontend/src/composables/useGamesApi.ts` 与 `frontend/src/services/queryClient.ts`。Pinia 持有共享客户端状态，localStorage 只存小型非敏感偏好。
- 即时保存复用 `frontend/src/composables/useScriptSaveMutation.ts` 等现有队列，绑定原目标和字段快照，失败保留编辑状态，切换目标及离页处理未完成的写入。
- API 错误处理参考 `frontend/src/composables/useFluxdownInstallApi.ts`，分别处理传输异常与业务失败。托管维护使用 `frontend/src/composables/useTaskApi.ts` 的 `requestUserUpdateStart`。
- 宿主使用生成客户端，插件原生页面通过 `props.panel`（`panel.request` / `panel.saveConfig` / `panel.openPage`）与 `__AUTO_MAS_HOST__` 协作并随 wheel 交付。通用编辑器、标准块、独立子页与保存流见 [插件 UI 协议](../../../docs/plugin/ui.md)。

## 匿名遥测

- 用户可见流程变化时先查 `frontend/electron/services/analyticsCoverage.md`，由掌握结果的一方记录一次，保留受理、完成、未知等真实语义。FluxDown 安装和 `requestUserUpdateStart` 返回任务标识仅表示受理。
- 复用 composable 或主进程观察点，关联标识留在本机。属性经 `frontend/electron/services/analyticsPolicy.ts` 的词表与白名单校验。ID、凭据、路径、任意文本和原始日志不上传。
- 修改事件时核对接线、结果、策略及覆盖台账。通过业务入口验证实际触发与去重。
