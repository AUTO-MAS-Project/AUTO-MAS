---
name: mas-host-frontend
description: "Use when changing host Vue or Electron UI, routing, API composables, queued saves, the shared iframe bridge, or anonymous analytics. Don't use for adapter-owned iframe implementation, community-specific behavior, or verification-only work."
---

# 宿主前端与遥测

## 视觉改动

- 改布局、组件层级、交互外观或主题前，用 Playwright 渲染概念图并交用户确认。宿主无法启动时可渲染独立概念页。仍然无法截图时报告障碍，视觉部分待截图和确认后实施，继续可独立完成的工作。
- 复用 `frontend/src/components/ui/` 和 Ant Design Vue（如 `AppPage`、`PageHeader`、`SectionCard`、`SettingRow`、`OptionCapsule`、`SwitchTile`、`StateView`）。窄布局长标签可用 `SettingRow` 的 stacked 模式。
- 固定合法输入 ≤ 3 项时禁止用 `a-select`：单值用只读展示 / `StatusChip`；二态开关用 `a-switch` / `SwitchTile`；2–3 项互斥选项用 `OptionCapsule`（表单中默认 `block` 对齐外沿，工具栏用 `size="small"`，密集表格用 `variant="subtle"`）；≥ 4 项或运行时动态选项再用 `a-select`。
- 复用 `AppModal`、`useConfirm`。普通弹层保留 Electron 标题栏和窗控可点击，低视口只保留一个纵向滚动容器。提交失败保留输入，图标按钮提供可访问名称。
- 宿主以 `html.dark` 和主题 token 为准。用应用主题开关检查明暗、低窗口及受影响状态，见 [CSS 审计](references/css-variable-audit.md)。
- 新建及原本不超过 500 行的 Vue 文件保持不超过 500 行。已有超限组件局部修复保持不增长，扩展时抽出受影响职责并缩短原文件。

## 请求、导航与保存

- 路径导航使用 `frontend/src/router/index.ts` 的 `navigateTo`。共享服务端读取复用 Vue Query，参考 `frontend/src/composables/useGamesApi.ts` 与 `frontend/src/services/queryClient.ts`。Pinia 持有共享客户端状态，localStorage 只存小型非敏感偏好。
- 即时保存复用 `frontend/src/composables/useScriptSaveMutation.ts` 等现有队列，绑定原目标和字段快照，失败保留编辑状态，切换目标及离页处理未完成的写入。
- API 错误处理参考 `frontend/src/composables/useFluxdownInstallApi.ts`，分别处理传输异常与业务失败。托管维护使用 `frontend/src/composables/useTaskApi.ts` 的 `requestUserUpdateStart`。
- 宿主使用生成客户端，插件面板通过 `panel.request` 和宿主 SDK 调用并随 wheel 交付。通用编辑器、iframe 桥、主题投影和保存流见 [插件 UI 协议](../../../docs/plugin/ui.md)。

## 匿名遥测

- 用户可见流程变化时先查 `frontend/electron/services/analyticsCoverage.md`，由掌握结果的一方记录一次，保留受理、完成、未知等真实语义。FluxDown 安装和 `requestUserUpdateStart` 返回任务标识仅表示受理。
- 复用 composable 或主进程观察点，关联标识留在本机。属性经 `frontend/electron/services/analyticsPolicy.ts` 的词表与白名单校验。ID、凭据、路径、任意文本和原始日志不上传。
- 修改事件时核对接线、结果、策略及覆盖台账。通过业务入口验证实际触发与去重。
