/**
 * AUTO-MAS 插件前端标准 TypeScript 声明（panelApi: 2）。
 *
 * 规范真源：主仓库 `docs/plugin/panel-sdk.d.ts`。
 * 插件仓库可直接整份复制到 `frontend/src/env.d.ts`，无需手写重复的宿主接口定义。
 * 把本文件复制到 env.d.ts 是允许的；禁止各仓自己再实现一份 usePanel。
 *
 * 与 docs/plugin/frontend-architecture.md 冲突时以架构文为准。
 * 29 个 ui/blocks 导出目前仍是 AnyComponent = any，替换真实签名是 Phase A 的 A-02，不在本文件这一轮提前做完编码。
 */

declare module '@auto-mas/host' {
  import type { ComputedRef } from 'vue'

  export type PluginPanelValue = string | number | boolean | null
  export type PluginPanelFields = Record<string, PluginPanelValue>
  export type PluginPanelConfig = Record<string, PluginPanelFields>
  export type PluginPanelSeverity = 'info' | 'success' | 'warning' | 'error'

  export interface PluginPanelChange {
    group: string
    field: string
    /** SDK 现为 PluginPanelValue；运行时 PluginUiChange.value 是 unknown。差异留给专门类型项，本轮不改签名。 */
    value: PluginPanelValue
  }

  export interface PluginPanelTarget {
    kind: 'script' | 'setup' | 'user' | 'plan' | 'settings' | 'notification' | 'tools'
    scriptId: string | null
    userId: string | null
    planId: string | null
    day?: string | null
    configUid: string
    pluginId?: string | null
    channelId?: string | null
  }

  export interface PluginPanelRequestResult<T = unknown> {
    ok: boolean
    status: number
    data: T & { code?: number; message?: string; detail?: string }
  }

  /**
   * SDK 现为本结构。运行时 PluginUiSaveResult 是判别联合：
   *   成功：{ ok: true; readbackRevision?: number }
   *   失败：{ ok: false; code: string; message: string; fieldErrors?: Record<string, string> }
   * 差异留给专门类型项，本轮不改签名。
   */
  export interface PluginPanelSaveResult {
    ok: boolean
    code?: string
    message?: string
  }

  export interface PluginPanelPickPathOptions {
    mode: 'file' | 'folder'
    title?: string
    defaultPath?: string
    filters?: Array<{ name: string; extensions: string[] }>
  }

  export interface PluginPanelPickPathResult {
    cancelled?: boolean
    path?: string | null
    ok?: boolean
    code?: string
  }

  export interface PluginPanelConfirmOptions {
    title?: string
    message: string
    confirmText?: string
    cancelText?: string
    danger?: boolean
  }

  /**
   * 运行时已有（usePluginUiRuntime 的 mount）。
   * 形状对齐 FrontendSurfaceMount 并加上 entry / styles。本项按现有行为补进契约，不发明新字段。
   */
  export interface PluginPanelMount {
    pageId: string
    pluginName: string
    revision: string
    activationId: string
    artifacts: Record<string, unknown>
    entry: string
    styles?: string[]
  }

  /** 运行时已有。translate() 的入参。 */
  export type PluginPanelTranslationKey = string | { key: string; params?: Record<string, unknown> }

  /**
   * 运行时已有的 groups 项。hints 的字段形状与声明式 ComponentHint 相同；
   * 正式类型名 DeclarativeHint 在 Phase A 的 A-04 写入，本项不提前发明新字段。
   */
  export interface PluginPanelGroup {
    name: string
    hints: ReadonlyArray<object>
  }

  export interface PluginPanelContext {
    /** 运行时已有。挂载元信息。 */
    readonly mount: PluginPanelMount
    readonly target: PluginPanelTarget
    readonly surface: PluginPanelTarget['kind']
    readonly locale: ComputedRef<string>
    readonly locked: ComputedRef<boolean>
    readonly busy: ComputedRef<boolean>
    readonly values: ComputedRef<PluginPanelConfig>
    readonly fieldErrors: ComputedRef<Record<string, string>>
    /** 运行时已有。配置分组与声明式 hint。 */
    readonly groups: ComputedRef<PluginPanelGroup[]>
    readonly configRevision: ComputedRef<number>
    /**
     * 以下五个字段 SDK 现为可选；运行时均为必填 ComputedRef。
     * 差异留给专门类型项，本轮不改签名。
     */
    readonly scriptName?: ComputedRef<string>
    readonly scriptType?: ComputedRef<string>
    readonly hasBackupTargets?: ComputedRef<boolean>
    readonly nativeSessionActive?: ComputedRef<boolean>
    readonly nativeSessionLoading?: ComputedRef<boolean>
    t: (key: string, params?: Record<string, unknown>) => string
    /** 运行时已有。按现有行为补进契约。 */
    translate: (keys: PluginPanelTranslationKey[]) => {
      locale: string
      revision: number
      messages: Record<string, string>
    }
    request: <T = unknown>(
      method: string,
      path: string,
      body?: unknown
    ) => Promise<PluginPanelRequestResult<T>>
    requestLocal?: <T = unknown>(
      method: string,
      path: string,
      body?: unknown
    ) => Promise<PluginPanelRequestResult<T>>
    saveConfig: (
      changes: PluginPanelChange[],
      phase?: 'draft' | 'commit'
    ) => Promise<PluginPanelSaveResult>
    runAction: (
      group: string,
      field: string,
      value?: unknown
    ) => Promise<'success' | 'cancelled' | 'error'>
    pickPath: (options: PluginPanelPickPathOptions) => Promise<PluginPanelPickPathResult>
    confirm: (options: PluginPanelConfirmOptions) => Promise<{ confirmed: boolean }>
    notify: (severity: PluginPanelSeverity, message: string) => void
    openPage: (pageId: string, query?: Record<string, string>) => void
    back: () => void
    openExternal: (url: string) => void
    openScriptSettings?: () => void
    startNativeSession?: () => Promise<void>
    openRestoreModal?: () => void
    onConfigReloaded: (listener: (revision: number) => void) => () => void
    showDesktopSession?: () => boolean
    onDesktopSessionChange?: (listener: (id: unknown) => void) => () => void
  }

  /*
   * 目标形态（当前代码还没有 usePanel，也还没有 __AUTO_MAS_HOST__.host 键）。
   *
   * 当前只保留目标签名。提前加入正式值声明会让编译器在插件把本文件复制到
   * env.d.ts 后放行 import { usePanel }。此时宿主尚无 host 键，运行时调用会
   * 触发 TypeError，导致页面初始化失败。
   * 正式 export function usePanel 值声明由 CUT-03 落地，与 CUT-01/02 的宿主实现、
   * CUT-04 的 build.mjs 映射和 CUT-05 的挂载测试同批交付。
   *
   * 签名锁定：
   *   export function usePanel(panel: PluginPanelContext): PluginPanelContext
   *
   * - 入参必须是宿主已经注入的 panel，禁止在内部重新 fetch 配置。
   * - 返回值就是 PluginPanelContext，同一写入口仍是 saveConfig。
   *   不新增 update / commit / submitted 或其他配置 API。
   * - 写操作在内部进入 useSaveQueue。读路径不复制一份配置
   *   （仍用 panel.values + panel.configRevision）。
   * - 实现是代理还是同一对象，合同不必规定；但宿主注入的
   *   panel.saveConfig 本身不能成为绕过队列的第二条路。
   * - 插件仓统一写：const panel = usePanel(props.panel)
   *   必须从 '@auto-mas/host' 调用；禁止再包一层，禁止各仓自己实现一份。
   *   把本文件复制到 env.d.ts 除外。
   */
}

declare module '@auto-mas/ui' {
  type AnyComponent = any
  export const AppModal: AnyComponent
  export const AppPage: AnyComponent
  export const ConfigEditShell: AnyComponent
  export const ConfirmActionButton: AnyComponent
  export const FieldLabelWithHint: AnyComponent
  export const MirrorCdkStatusHint: AnyComponent
  export const NoData: AnyComponent
  export const NumberStepper: AnyComponent
  export const PageHeader: AnyComponent
  export const PageSurface: AnyComponent
  export const PathPickerField: AnyComponent
  export const PipelineRow: AnyComponent
  export const ProgramUpdateSettings: AnyComponent
  export const ScriptHardTimeoutField: AnyComponent
  export const ScriptRunLimitField: AnyComponent
  export const SectionCard: AnyComponent
  export const SettingRow: AnyComponent
  export const StateView: AnyComponent
  export const StatusChip: AnyComponent
  export const SwitchTile: AnyComponent
  export const UpdatePackageMode: AnyComponent
}

declare module '@auto-mas/blocks' {
  type AnyComponent = any
  export const BasicInfoBlock: AnyComponent
  export const ConfigSourceBlock: AnyComponent
  export const DeclarativeGroup: AnyComponent
  export const GameBindingBlock: AnyComponent
  export const MaintenanceBlock: AnyComponent
  export const NotifyBlock: AnyComponent
  export const ScriptHooksBlock: AnyComponent
  export const WebhooksBlock: AnyComponent
}

/**
 * createCustomControl 等可选接口的类型。
 * 这不是与 @auto-mas/ui、@auto-mas/blocks 并列的第三层零件，也不是地基。
 * 插件常规页面不要依赖本模块作为分层基础。
 */
declare module '@auto-mas/controls' {
  import type { Component } from 'vue'
  export type PluginControlValueType = 'string' | 'number' | 'boolean' | 'array' | 'object' | 'any'
  export interface CustomControlSpec {
    name: string
    component: Component
    valueType: PluginControlValueType
    validateValue?: (value: unknown) => boolean
  }
  export const DEFAULT_DROPDOWN_LIST_HEIGHT: number
  export const DEFAULT_DROPDOWN_OVERLAY_STYLE: Readonly<{ maxHeight: string; overflowY: string }>
  export const DeclarativeControl: Component
  export function resolvePluginPopupContainer(triggerNode?: HTMLElement): HTMLElement
  export function createCustomControl(spec: CustomControlSpec): Component
}

declare module 'vue-i18n' {
  import type { Ref } from 'vue'
  export function useI18n(): {
    t: (key: string, params?: Record<string, unknown>) => string
    te: (key: string) => boolean
    locale: Ref<string>
  }
}

declare module 'vuedraggable' {
  const draggable: any
  export default draggable
}
