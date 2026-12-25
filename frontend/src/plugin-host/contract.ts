import type { ComputedRef } from 'vue'
import type { ConfigOperation } from '@/platform/config/scriptConfig'
import type { SettingsValues } from '@/platform/plugins/usePluginSettingsDraft'
import type { ComponentHint, FrontendSurfaceMount, PanelComponentArtifact } from '@/api'
import type { BlueprintNode } from './composition/blueprint'
import type { EnqueuePanelWrite } from './runtime/panelWriter'

export interface PluginUiTarget {
  kind: 'script' | 'setup' | 'user' | 'plan' | 'settings' | 'notification' | 'tools' | 'game'
  pluginId?: string | null
  channelId?: string | null
  scriptId: string | null
  userId: string | null
  planId: string | null
  day?: string
  configUid: string
}

export interface PluginUiChange {
  group: string
  field: string
  value: unknown
}

export const PLUGIN_UI_SEVERITIES = ['info', 'success', 'warning', 'error'] as const
export type PluginUiSeverity = (typeof PLUGIN_UI_SEVERITIES)[number]
export type WheelMount = FrontendSurfaceMount & {
  entry?: string
  styles?: string[]
  components?: Record<string, PanelComponentArtifact>
  blueprint?: BlueprintNode[]
}

export interface PluginPanelLeaveContext {
  readonly signal: AbortSignal
  confirm: PanelCoreContext['confirm']
}

export type PluginPanelLeaveGuard = (context: PluginPanelLeaveContext) => Promise<boolean> | boolean

export type PluginUiSaveResult =
  | { ok: true; readbackRevision?: number }
  | { ok: false; code: string; message: string; fieldErrors?: Record<string, string> }

export type PluginEditorGuard = (
  deadline?: number,
  signal?: AbortSignal,
  scope?: 'checkpoint' | 'leave' | 'all'
) => Promise<boolean>

export interface PluginUiEditor {
  locale: string
  locked: boolean
  busy: boolean
  groups: { name: string; hints: ComponentHint[] }[]
  values: SettingsValues
  fieldErrors?: Record<string, string>
  configRevision: number
  scriptName?: string
  scriptType?: string
  hasBackupTargets?: boolean
  nativeSessionActive?: boolean
  nativeSessionLoading?: boolean
  waitForRead?: () => Promise<unknown>
  enqueueCommit?: EnqueuePanelWrite
  checkpoint?: (signal: AbortSignal) => Promise<boolean>
  registerBeforeLeave?: (guard: PluginEditorGuard) => () => void
  save: (
    changes: PluginUiChange[],
    commit: boolean,
    checkpointSignal?: AbortSignal
  ) => Promise<PluginUiSaveResult>
  runAction: (
    group: string,
    hint: ComponentHint,
    canRun: () => boolean
  ) => Promise<'success' | 'cancelled' | 'error'>
  notify: (severity: PluginUiSeverity, message: string) => void
  openPage?: (pageId: string, query?: Record<string, string>) => void
  back?: () => void
  openScriptSettings?: () => void
  startNativeSession?: (operation?: ConfigOperation) => Promise<void> | void
  openRestoreModal?: () => void
}

export type TranslationKey = string | { key: string; params?: Record<string, unknown> }

export interface PluginPanelRequestResult {
  ok: boolean
  status: number
  data: unknown
}

/** 所有挂载面共有的核心能力。 */
export interface PanelCoreContext {
  readonly mount: WheelMount
  readonly target: PluginUiTarget
  readonly surface: PluginUiTarget['kind']
  readonly locale: ComputedRef<string>
  readonly locked: ComputedRef<boolean>
  readonly busy: ComputedRef<boolean>
  readonly values: ComputedRef<SettingsValues>
  readonly fieldErrors: ComputedRef<Record<string, string>>
  readonly groups: ComputedRef<{ name: string; hints: ComponentHint[] }[]>
  readonly configRevision: ComputedRef<number>
  translate: (keys: TranslationKey[]) => {
    locale: string
    revision: number
    messages: Record<string, string>
  }
  t: (key: string, params?: Record<string, unknown>) => string
  request: (method: string, path: string, body?: unknown) => Promise<PluginPanelRequestResult>
  pickPath: (options: {
    mode: 'file' | 'folder'
    title?: string
    defaultPath?: string
    filters?: Array<{ name: string; extensions: string[] }>
  }) => Promise<{ cancelled?: boolean; path?: string | null; ok?: boolean; code?: string }>
  confirm: (options: {
    title?: string
    message: string
    confirmText?: string
    cancelText?: string
    danger?: boolean
  }) => Promise<{ confirmed: boolean }>
  notify: (severity: PluginUiSeverity, message: string) => void
  openExternal: (url: string) => void
  /** 仅订阅当前启用实例的同名事件。指定了目标的消息只投递给对应配置。 */
  onEvent<T extends object>(event: string, listener: (payload: T) => void): () => void
  onConfigReloaded: (listener: (revision: number) => void) => () => void
}

/** 可写配置面的读写、动作与离页守卫能力。 */
export interface PanelSaveCapability {
  readonly editPhase?: 'draft'
  checkpoint?: () => Promise<boolean>
  saveConfig: (changes: PluginUiChange[], phase?: 'draft' | 'commit') => Promise<PluginUiSaveResult>
  registerBeforeLeave?: (
    guard: PluginPanelLeaveGuard,
    options?: { checkpoint?: boolean }
  ) => () => void
  runAction: (group: string, field: string) => Promise<'success' | 'cancelled' | 'error'>
}

/** 配置编辑页（托管 / 首次设置 / 账号 / 计划）提供的宿主导航与原生会话能力。 */
export interface ScriptEditorCapability {
  readonly scriptName: ComputedRef<string>
  readonly scriptType: ComputedRef<string>
  readonly hasBackupTargets: ComputedRef<boolean>
  readonly nativeSessionActive: ComputedRef<boolean>
  readonly nativeSessionLoading: ComputedRef<boolean>
  openPage: (pageId: string, query?: Record<string, string>) => void
  back: () => void
  openScriptSettings: () => void
  startNativeSession: (operation?: ConfigOperation) => Promise<void>
  openRestoreModal: () => void
}

/** tools 工具页专属的本机授权与桌面预览能力。 */
export interface ToolCapability {
  requestLocal?: (method: string, path: string, body?: unknown) => Promise<PluginPanelRequestResult>
  showDesktopSession?: () => boolean
  onDesktopSessionChange?: (listener: (id: unknown) => void) => () => void
}

/**
 * 宿主向插件注入的完整面板上下文。
 * 运行时仍为同一扁平对象以兼容现有 panelApi: 2 插件；类型按正交能力组合。
 */
export type PluginPanelContext = PanelCoreContext &
  PanelSaveCapability &
  ScriptEditorCapability &
  ToolCapability

/** game 挂载位只读快照上下文，不暴露 saveConfig。 */
export type GamePanelContext<T extends object = Record<string, unknown>> = Omit<
  PluginPanelContext,
  'values' | 'surface' | 'saveConfig'
> & {
  readonly surface: 'game'
  readonly values: ComputedRef<{ readonly ui: { readonly maintenance?: Readonly<T> | null } }>
}
