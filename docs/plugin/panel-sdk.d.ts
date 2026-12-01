/**
 * AUTO-MAS 插件前端标准 TypeScript 声明（panelApi: 2）。
 *
 * 规范真源：主仓库 `docs/plugin/panel-sdk.d.ts`。
 * 插件仓库可直接整份复制到 `frontend/src/env.d.ts`，无需手写重复的宿主接口定义。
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

  export interface PluginPanelContext {
    readonly target: PluginPanelTarget
    readonly surface: PluginPanelTarget['kind']
    readonly locale: ComputedRef<string>
    readonly locked: ComputedRef<boolean>
    readonly busy: ComputedRef<boolean>
    readonly values: ComputedRef<PluginPanelConfig>
    readonly fieldErrors: ComputedRef<Record<string, string>>
    readonly configRevision: ComputedRef<number>
    readonly scriptName?: ComputedRef<string>
    readonly scriptType?: ComputedRef<string>
    readonly hasBackupTargets?: ComputedRef<boolean>
    readonly nativeSessionActive?: ComputedRef<boolean>
    readonly nativeSessionLoading?: ComputedRef<boolean>
    t: (key: string, params?: Record<string, unknown>) => string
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
