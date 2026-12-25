/**
 * AUTO-MAS 插件前端标准 TypeScript 声明（panelApi: 2）。
 *
 * 规范真源：主仓库 `docs/plugin/panel-sdk.d.ts`。
 * 插件仓库可直接整份复制到 `frontend/src/env.d.ts`，无需手写重复的宿主接口定义。
 * 把本文件复制到 env.d.ts 是允许的；禁止各仓自己再实现一份 usePanel。
 *
 * 与 docs/plugin/frontend-architecture.md 冲突时以架构文为准。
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
    value: unknown
  }

  export interface PluginPanelTarget {
    kind: 'script' | 'setup' | 'user' | 'plan' | 'settings' | 'notification' | 'tools' | 'game'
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

  export type PluginPanelSaveResult =
    | { ok: true; readbackRevision?: number }
    | { ok: false; code: string; message: string; fieldErrors?: Record<string, string> }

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

  export interface PluginPanelComponentArtifact {
    kind: 'control' | 'block'
    entry: string
  }

  /** 页面挂载信息，与宿主 FrontendSurfaceMount 及已解析的入口或蓝图对齐。 */
  export interface PluginPanelMount {
    pageId: string
    pluginName: string
    revision: string
    activationId: string
    artifacts: Record<
      string,
      {
        entry?: string | null
        panelApi: number
        styles?: string[]
        components?: Record<string, PluginPanelComponentArtifact>
        blueprint?: Array<import('@auto-mas/controls').BlueprintNode>
      }
    >
    entry?: string
    styles?: string[]
    components?: Record<string, PluginPanelComponentArtifact>
    blueprint?: Array<import('@auto-mas/controls').BlueprintNode>
  }

  /** 运行时已有。translate() 的入参。 */
  export type PluginPanelTranslationKey = string | { key: string; params?: Record<string, unknown> }

  /** 与宿主 OpenAPI 的 ComponentHint 对齐。 */
  export interface DeclarativeHint {
    field?: string
    description?: string | null
    component?: string
    secret?: boolean
    editable?: boolean
    state?: 'idle' | 'busy' | 'cancelling'
    cancellable?: boolean
    masked?: boolean
    format?: string | null
    path_kind?: 'file' | 'folder' | 'any' | null
    path_extensions?: string[]
    path_must_exist?: boolean
    min?: number | null
    max?: number | null
    precision?: number
    /** 字段在 24 格动态布局中的列宽（1—24）；省略时使用控件默认宽度。 */
    span?: number
    step?: number
    options?: Array<{ value: string | number | boolean; label?: string }> | null
    multiple?: boolean
    ordered?: boolean
    endpoint?: string | null
    option_source?: string
    /** 选项请求的参数名到字段路径（组.字段）的映射。$uid 仅表示当前配置的 uid，不是字段路径。 */
    depends_on?: Record<string, string>
    action_ref?: string
    plan_type?: string
    deps?: string[] | null
    widget?: string | null
    /** 分组级实时显隐：按编辑稿中的字段值决定是否展示，不需要先保存。 */
    show_when?: Record<string, Array<string | number | boolean>>
  }

  export interface PluginPanelGroup {
    name: string
    hints: readonly DeclarativeHint[]
  }

  export interface PluginPanelLeaveContext {
    /** 本次守卫执行专属的中止信号；守卫结束、超时、取消或面板卸载后自动 abort。 */
    readonly signal: AbortSignal
    /** 绑定本次守卫生命周期的确认弹窗；超时或取消时自动关闭，已结束的守卫再次调用将直接返回 { confirmed: false }。 */
    confirm: (options: PluginPanelConfirmOptions) => Promise<{ confirmed: boolean }>
  }

  export type PluginPanelLeaveGuard = (
    context: PluginPanelLeaveContext
  ) => Promise<boolean> | boolean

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
     * 以下五个字段在运行时均为必填 ComputedRef；SDK 暂保留可选以兼容既有插件。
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
    /** 启用 Checkpoint 的编辑页将普通输入暂存，旧宿主不提供此字段。 */
    readonly editPhase?: 'draft'
    /** 在依赖最新配置的业务动作前调用，返回 false 时必须停止动作。 */
    checkpoint?: () => Promise<boolean>
    saveConfig: (
      changes: PluginPanelChange[],
      phase?: 'draft' | 'commit'
    ) => Promise<PluginPanelSaveResult>
    /**
     * 切换子页、切换账号、离开配置编辑页或正常关闭应用前执行。返回 false 拦截，返回 true 放行。
     * 返回手动注销函数；面板卸载、重载或降级时由宿主自动清理。
     * 单次离页或关窗中所有插件守卫共用 10 秒。守卫抛错或超时时，宿主中止本次离开，关闭守卫弹窗并保留草稿。
     * 如需在守卫内弹确认，请使用入参 `context.confirm` 并尊重 `context.signal`（勿用面板级 `panel.confirm`）；仍建议以冲刷在途写入与快速校验为主，避免长耗时交互确认。
     * 旧宿主或未接入离页守卫的宿主容器中为 undefined。
     */
    registerBeforeLeave?: (guard: PluginPanelLeaveGuard, options?: { checkpoint?: boolean }) => () => void
    runAction: (
      group: string,
      field: string
    ) => Promise<'success' | 'cancelled' | 'error'>
    pickPath: (options: PluginPanelPickPathOptions) => Promise<PluginPanelPickPathResult>
    confirm: (options: PluginPanelConfirmOptions) => Promise<{ confirmed: boolean }>
    notify: (severity: PluginPanelSeverity, message: string) => void
    /** 进入子页和返回主编辑页都会先保存。守卫拒绝或保存失败时停留在原页。 */
    openPage: (pageId: string, query?: Record<string, string>) => void
    back: () => void
    /** 使用系统默认应用打开 HTTP(S) 或邮件链接。 */
    openExternal: (url: string) => void
    openScriptSettings?: () => void
    startNativeSession?: (operation?: 'config' | 'view') => Promise<void>
    /** 定位配置页末尾的恢复分组；插件子页沿用恢复弹窗。 */
    openRestoreModal?: () => void
    /** 仅订阅当前启用实例的同名事件。指定了目标的消息只投递给对应配置。 */
    onEvent<T extends object>(event: string, listener: (payload: T) => void): () => void
    onConfigReloaded: (listener: (revision: number) => void) => () => void
    showDesktopSession?: () => boolean
    onDesktopSessionChange?: (listener: (id: unknown) => void) => () => void
  }

  /**
   * 由宿主的 __AUTO_MAS_HOST__.host 提供。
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
  /** game 挂载位只展示当前目标的运行态快照。业务结构由所属插件声明。 */
  export type GamePanelContext<T extends object = Record<string, unknown>> =
    Omit<PluginPanelContext, 'values' | 'surface' | 'saveConfig'> & {
      readonly surface: 'game'
      readonly values: ComputedRef<{ readonly ui: { readonly maintenance?: Readonly<T> | null } }>
    }

  export function usePanel<T extends object>(panel: GamePanelContext<T>): GamePanelContext<T>
  export function usePanel(
    panel: PluginPanelContext,
    options?: { checkpoint?: boolean }
  ): PluginPanelContext
}

declare module '@auto-mas/ui' {
  import type { ButtonProps, EmptyProps } from 'ant-design-vue'
  import type {
    Component,
    CSSProperties,
    DefineSetupFnComponent,
    PublicProps,
    SlotsType,
    VNode,
  } from 'vue'

  type UiComponent<
    Props extends Record<string, unknown>,
    Events extends Record<string, unknown[]> = {},
    Slots extends Record<string, object> = {},
  > = DefineSetupFnComponent<
    Props,
    { [Event in keyof Events]: (...args: Events[Event]) => void },
    SlotsType<Slots>
  >

  type SimpleSlots<Names extends string> = Partial<Record<Names, {}>>
  type NoDataSize = 'sm' | 'md' | 'lg'
  type UpdateChannel = 'stable' | 'beta'
  type PackageMode = 'full' | 'incremental'

  type PathPickerProps<T> = PublicProps & {
    modelValue: T
    'onUpdate:modelValue'?: (value: T) => void
    mode: 'file' | 'folder'
    placeholder: string
    pickLabel: string
    size?: 'large' | 'middle'
    disabled?: boolean
    pickDisabled?: boolean
    onPick?: () => void
  }
  type PathPickerContext<T> = {
    props: PathPickerProps<T>
    slots: {
      'before-pick'?: () => VNode[]
      'after-pick'?: () => VNode[]
    }
    emit: {
      (event: 'pick'): void
      (event: 'update:modelValue', value: T): void
    }
  }
  type RunLimitProps<T> = PublicProps & {
    modelValue: T
    'onUpdate:modelValue'?: (value: T) => void
    kind: 'daily' | 'retry' | 'timeout'
    label: string
    hint: string
    enhanced?: boolean
    onSave?: (value: T) => void
    onChange?: (value: number | string | null) => void
  }
  type RunLimitContext<T> = {
    props: RunLimitProps<T>
    emit: {
      (event: 'update:modelValue' | 'save', value: T): void
      (event: 'change', value: number | string | null): void
    }
  }

  export type AppModalSize = 'sm' | 'md' | 'lg' | 'xl' | 'full'
  export type AppModalFooterMode = 'confirm' | 'close' | 'none' | 'custom'
  export type AppModalLayer = 'default' | 'nested' | 'blocking'
  type AppModalComponent = UiComponent<
    {
      open: boolean
      size?: AppModalSize
      width?: number | string
      title?: string
      subtitle?: string
      icon?: Component
      footer?: AppModalFooterMode
      okText?: string
      cancelText?: string
      okDanger?: boolean
      okDisabled?: boolean
      submitting?: boolean
      dirty?: boolean
      sessionKey?: string | number | symbol | null
      dirtyTitle?: string
      dirtyDescription?: string
      dirtyOkText?: string
      dirtyCancelText?: string
      scroll?: 'body' | 'none'
      layer?: AppModalLayer
      zIndex?: number
      centered?: boolean
      destroyOnClose?: boolean
      maskClosable?: boolean
      closable?: boolean
      keyboard?: boolean
      wrapClassName?: string
    },
    { 'update:open': [open: boolean]; ok: []; cancel: [] },
    SimpleSlots<'header' | 'header-extra' | 'default' | 'footer' | 'footer-left'>
  >
  export const AppModal: new (
    props: InstanceType<AppModalComponent>['$props']
  ) => InstanceType<AppModalComponent> & { requestClose: () => Promise<boolean> }
  export const AppPage: UiComponent<
    { layout?: 'scroll' | 'fill'; maxWidth?: number | string },
    {},
    SimpleSlots<'default'>
  >
  export const ConfigEditShell: UiComponent<
    {
      loading?: boolean
      error?: string | null
      loadingTip?: string
      maxWidth?: number | string
      surface?: boolean
    },
    { retry: [] },
    SimpleSlots<'header' | 'banner' | 'default' | 'footer' | 'overlay'>
  >
  export const ConfirmActionButton: UiComponent<
    {
      risk?: 'low' | 'high'
      tone?: 'danger' | 'warning' | 'info'
      title: string
      description?: string
      okText?: string
      cancelText?: string
      overlayStyle?: CSSProperties
      danger?: boolean
      type?: ButtonProps['type']
      size?: ButtonProps['size']
      disabled?: boolean
      loading?: boolean
      confirm: () => void | Promise<unknown>
    },
    {},
    SimpleSlots<'default' | 'icon'>
  >
  export const FieldLabelWithHint: UiComponent<{
    text?: string
    hint?: string
    variant?: 'secondary' | 'form'
  }>
  export const MirrorCdkStatusHint: UiComponent<
    {
      state: { status: string; expiredTime?: number | null; usingGlobalCdk?: boolean } | null
      checking: boolean
    },
    { retry: [] }
  >
  export const NoData: UiComponent<
    {
      title?: string
      description?: EmptyProps['description']
      size?: NoDataSize
      imageStyle?: EmptyProps['imageStyle']
    },
    {},
    SimpleSlots<'default' | 'description'>
  >
  export const NumberStepper: UiComponent<
    {
      modelValue: number | null | undefined
      min?: number
      max?: number
      step?: number
      precision?: number
      unit?: string
      /** 当前数值的替代文案，聚焦编辑时恢复数字。 */
      valueLabel?: string
      /** @deprecated 即将移除，改用 valueLabel。 */
      zeroLabel?: string
      disabled?: boolean
      ariaLabel?: string
    },
    {
      'update:modelValue': [value: number | null]
      change: [value: number | null]
      blur: []
      step: []
    }
  >
  export type OptionCapsuleValue = string | number | boolean
  export interface OptionCapsuleOption {
    label: string
    value: OptionCapsuleValue
    disabled?: boolean
    badge?: string
    hint?: string
  }
  export const OptionCapsule: UiComponent<
    {
      value?: OptionCapsuleValue | null
      options: readonly OptionCapsuleOption[]
      size?: 'middle' | 'small'
      variant?: 'filled' | 'subtle'
      block?: boolean
      disabled?: boolean
      ariaLabel?: string
    },
    {
      'update:value': [value: OptionCapsuleValue]
      change: [value: OptionCapsuleValue]
    }
  >
  export const PageHeader: UiComponent<
    { title?: string; subtitle?: string; icon?: unknown },
    {},
    SimpleSlots<'leading' | 'title' | 'meta' | 'search' | 'actions'>
  >
  export const PageSurface: UiComponent<
    {
      variant?: 'surface' | 'section' | 'transparent'
      padding?: 'none' | 'sm' | 'md'
      scrollable?: boolean
    },
    {},
    SimpleSlots<'default'>
  >
  export function PathPickerField<T extends string | null | undefined>(
    props: PathPickerProps<T>,
    context?: Pick<PathPickerContext<T>, 'slots' | 'emit'>
  ): VNode & { __ctx?: PathPickerContext<T> }
  export const PipelineRow: UiComponent<
    {
      name: string
      checked: boolean
      step?: number
      summary?: string
      disabled?: boolean
      hasDetail?: boolean
      hint?: string
      toggleable?: boolean
    },
    { change: [checked: boolean] },
    SimpleSlots<'default' | 'summary' | 'actions'>
  >
  export const ProgramUpdateSettings: UiComponent<
    {
      ready: boolean
      enabled: boolean
      channel: UpdateChannel
      cdk: string
      title: string
      hint: string
      cdkHint: string
      variant?: 'plain' | 'card'
      icon?: Component
    },
    {
      enabled: [value: boolean]
      channel: [value: UpdateChannel]
      cdk: [value: string]
      saveCdk: []
    },
    SimpleSlots<'package-mode' | 'cdk-status'>
  >
  export const ScriptHardTimeoutField: UiComponent<
    { value: number; fullWidth?: boolean },
    { 'update:value': [value: number]; save: [] }
  >
  export function ScriptRunLimitField<T extends number | null | undefined>(
    props: RunLimitProps<T>,
    context?: Pick<RunLimitContext<T>, 'emit'>
  ): VNode & { __ctx?: RunLimitContext<T> }
  export const SectionCard: UiComponent<
    {
      title?: string
      subtitle?: string
      icon?: Component
      variant?: 'card' | 'plain' | 'sub'
      density?: 'default' | 'compact'
      collapsible?: boolean | 'header'
      anchorId?: string
      collapsed?: boolean
    },
    { 'update:collapsed': [collapsed: boolean] },
    SimpleSlots<'default' | 'leading' | 'title' | 'actions' | 'footer'>
  >
  export const SettingRow: UiComponent<
    {
      label?: string
      hint?: string
      description?: string
      stacked?: boolean
      child?: boolean
      disabled?: boolean
      disabledReason?: string
      error?: string
    },
    {},
    SimpleSlots<'default' | 'label'>
  >
  export const StateView: UiComponent<
    {
      loading?: boolean
      error?: string | null
      empty?: boolean
      loadingTip?: string
      emptyTitle?: string
      emptyDescription?: string
      emptySize?: NoDataSize
      minHeight?: number | string
      overlayLoading?: boolean
    },
    { retry: [] },
    SimpleSlots<'default' | 'loading' | 'empty' | 'empty-action'> & {
      error?: (props: { error: string; retry: () => void }) => VNode[]
    }
  >
  export const StatusChip: UiComponent<
    { tone?: 'success' | 'warning' | 'error' | 'processing' | 'neutral'; dot?: boolean },
    {},
    SimpleSlots<'default'>
  >
  export const SwitchTile: UiComponent<
    {
      title: string
      checked: boolean
      description?: string
      icon?: Component
      variant?: 'tile' | 'card'
      disabled?: boolean
      loading?: boolean
    },
    { 'update:checked': [checked: boolean]; change: [checked: boolean] }
  >
  export const UpdatePackageMode: UiComponent<
    { modelValue: PackageMode; disabled?: boolean; size?: 'large' | 'middle' },
    { 'update:modelValue': [value: PackageMode]; change: [value: PackageMode] }
  >
}

declare module '@auto-mas/blocks' {
  import type { DefineSetupFnComponent, SlotsType } from 'vue'
  import type { PluginPanelContext } from '@auto-mas/host'

  type PanelProps = { panel: PluginPanelContext }
  type BasicInfoExtraFieldLayout = {
    field: string
    label?: string
    hint?: string
    tooltip?: string[]
    grid?: { xs?: number; md?: number; startRow?: boolean }
  }
  export type BasicInfoExtraField = BasicInfoExtraFieldLayout &
    (
      | {
          type?: 'text' | 'password' | 'select'
          placeholder?: string
          options?: Array<{ label: string; value: string }>
        }
      | { type: 'tag'; placeholder?: never; options?: never }
    )
  type BasicInfoHeading = {
    isEdit: boolean
    logoSrc: string
    saveStatus?: 'idle' | 'saving' | 'saved' | 'error'
    saveErrorMessage?: string
    onIconError?: (event: Event) => void
  }
  export type ConfigFieldBinding = { group: string; field: string }
  type ConfigModeOption = {
    value: boolean | string
    title: string
    description: string
    summary?: string
    icon?: 'database' | 'file' | 'setting'
    disabled?: boolean
    disabledReason?: string
  }

  export const BasicInfoBlock: DefineSetupFnComponent<
    PanelProps & { heading?: BasicInfoHeading; extraFields?: Array<string | BasicInfoExtraField> },
    {},
    SlotsType<{ default?: {} }>
  >
  export const ConfigRestoreBlock: DefineSetupFnComponent<PanelProps & { embedded?: boolean }>
  export const ConfigSourceBlock: DefineSetupFnComponent<
    PanelProps & {
      baseBinding?: ConfigFieldBinding
      quickConfigBinding?: ConfigFieldBinding
      options?: ConfigModeOption[]
      alertMessage?: string
      showActions?: boolean
      showQuickConfig?: boolean
      quickConfigReadonly?: boolean
      compact?: boolean
      embedded?: boolean
    }
  >
  /** 账号面的 info 分组使用宿主默认账号布局；其他分组保留声明式布局。 */
  export const DeclarativeGroup: DefineSetupFnComponent<
    PanelProps & { groups: string[]; registry?: import('@auto-mas/controls').PanelRegistry }
  >
  export const ExecutionSessionBlock: DefineSetupFnComponent<PanelProps>
  export const GameBindingBlock: DefineSetupFnComponent<PanelProps>
  export const NotifyBlock: DefineSetupFnComponent<PanelProps>
  export const ScriptHooksBlock: DefineSetupFnComponent<PanelProps>
  export const WebhooksBlock: DefineSetupFnComponent<PanelProps>
}

/**
 * createCustomControl、组件池与蓝图等可选接口的类型。
 */
declare module '@auto-mas/controls' {
  import type { Component, InjectionKey } from 'vue'
  import type { PluginPanelContext } from '@auto-mas/host'
  export type PluginControlValueType = 'string' | 'number' | 'boolean' | 'array' | 'object' | 'any'
  export interface CustomControlSpec {
    name: string
    component: Component
    valueType: PluginControlValueType
    validateValue?: (value: unknown) => boolean
  }
  export type RegisteredEntry =
    | { kind: 'control'; component: Component }
    | { kind: 'block'; component: Component }
  export interface PanelRegistry {
    register(name: string, entry: RegisteredEntry): void
    registerControl(name: string, component: Component): void
    registerBlock(name: string, component: Component): void
    resolve(name: string): RegisteredEntry | undefined
    resolveControl(name: string): Component | undefined
    resolveBlock(name: string): Component | undefined
    has(name: string): boolean
    names(): string[]
    extend(): PanelRegistry
  }
  export interface BlueprintNode {
    use: string
    key?: string
    group?: string
    field?: string
    showWhen?: Record<string, Array<string | number | boolean>>
    span?: number
    props?: Record<string, unknown>
  }
  export class PluginControlContractError extends Error {
    readonly code: string
    readonly controlName: string
    readonly expected: string
    constructor(code: string, controlName: string, message: string, expected: string)
  }
  export const DEFAULT_DROPDOWN_LIST_HEIGHT: number
  export const DEFAULT_DROPDOWN_OVERLAY_STYLE: Readonly<{ maxHeight: string; overflowY: string }>
  export const DeclarativeControl: Component
  export const BlueprintRenderer: Component
  export const PANEL_REGISTRY_KEY: InjectionKey<PanelRegistry>
  export const PANEL_CONTEXT_KEY: InjectionKey<PluginPanelContext>
  export function createPanelRegistry(parent?: PanelRegistry): PanelRegistry
  export function createHostRegistry(blocks: Record<string, Component>): PanelRegistry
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
