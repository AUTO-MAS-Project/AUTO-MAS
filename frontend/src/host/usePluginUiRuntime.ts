import { subscribe, unsubscribe } from '@/services/websocket/subscriptions'
import { WS_ID_PLUGIN, WS_PLUGIN_EVENT } from '@/services/websocket/types'
import type { ConfigOperation } from '@/composables/scriptConfig'
import {
  computed,
  getCurrentScope,
  nextTick,
  onScopeDispose,
  ref,
  shallowRef,
  watch,
  type Component,
  type ComputedRef,
} from 'vue'
import { useI18n } from 'vue-i18n'
import { adapterUpdateOutcome } from '@/utils/adapterAnalytics'
import {
  analyticsScriptType,
  beginAnalyticsOperation,
  getAnalyticsScriptType,
} from '@/utils/analytics'
import { apiOutcome } from '@/utils/featureAnalytics'
import { useShareAuthorization } from '@/composables/useShareAuthorization'
import { useConfirm } from '@/composables/useConfirm'
import { registerPanelWriter, type EnqueuePanelWrite } from './panelWriter'
import { createDeclarativeI18n } from '@/components/declarative/declarativeI18n'
import { i18nRevision } from '@/i18n'
import { isBrowserDevelopment } from '@/utils/environment'
import { OpenAPI, TriggerUiState, type ComponentHint, type FrontendSurfaceMount } from '@/api'
import { sameValue, type SettingsValues } from '@/composables/usePluginSettingsDraft'
import { openExternalUrl } from '@/utils/openExternal'
import { acquirePluginStyles, loadPluginPanelComponent } from '@/host/hostRuntime'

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

const severities = ['info', 'success', 'warning', 'error'] as const
export type PluginUiSeverity = (typeof severities)[number]
export type WheelMount = FrontendSurfaceMount & { entry: string; styles?: string[] }
export interface PluginPanelLeaveContext {
  readonly signal: AbortSignal
  confirm: PluginPanelContext['confirm']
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
  startNativeSession?: (operation?: ConfigOperation, day?: string) => Promise<void> | void
  openRestoreModal?: () => void
}

export type TranslationKey = string | { key: string; params?: Record<string, unknown> }

export interface PluginPanelRequestResult {
  ok: boolean
  status: number
  data: unknown
}

export interface PluginPanelContext {
  readonly shareAuthorization?: ReturnType<typeof useShareAuthorization>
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
  readonly scriptName: ComputedRef<string>
  readonly scriptType: ComputedRef<string>
  readonly hasBackupTargets: ComputedRef<boolean>
  readonly nativeSessionActive: ComputedRef<boolean>
  readonly nativeSessionLoading: ComputedRef<boolean>
  translate: (keys: TranslationKey[]) => {
    locale: string
    revision: number
    messages: Record<string, string>
  }
  t: (key: string, params?: Record<string, unknown>) => string
  request: (method: string, path: string, body?: unknown) => Promise<PluginPanelRequestResult>
  requestLocal?: (method: string, path: string, body?: unknown) => Promise<PluginPanelRequestResult>
  readonly editPhase?: 'draft'
  checkpoint?: () => Promise<boolean>
  saveConfig: (changes: PluginUiChange[], phase?: 'draft' | 'commit') => Promise<PluginUiSaveResult>
  registerBeforeLeave?: (
    guard: PluginPanelLeaveGuard,
    options?: { checkpoint?: boolean }
  ) => () => void
  runAction: (group: string, field: string) => Promise<'success' | 'cancelled' | 'error'>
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
  openPage: (pageId: string, query?: Record<string, string>) => void
  back: () => void
  openExternal: (url: string) => void
  openScriptSettings: () => void
  startNativeSession: (operation?: ConfigOperation, day?: string) => Promise<void>
  openRestoreModal: () => void
  /** 仅订阅当前启用实例的同名事件。指定了目标的消息只投递给对应配置。 */
  onEvent<T extends object>(event: string, listener: (payload: T) => void): () => void
  onConfigReloaded: (listener: (revision: number) => void) => () => void
  showDesktopSession?: () => boolean
  onDesktopSessionChange?: (listener: (id: unknown) => void) => () => void
}

export const PLUGIN_BEFORE_LEAVE_TIMEOUT_MS = 10_000
const requestMethods = new Set(['GET', 'POST', 'PUT', 'DELETE', 'PATCH'])
const hostPluginNamespaces = new Set(['installation', 'options', 'registry'])
const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && Object.getPrototypeOf(value) === Object.prototype

function readTranslationTemplate(messages: unknown, key: string): string | undefined {
  if (!isRecord(messages)) return
  let value: unknown = Object.prototype.hasOwnProperty.call(messages, key)
    ? messages[key]
    : messages
  if (value === messages) {
    for (const segment of key.split('.')) {
      if (!isRecord(value) || !Object.prototype.hasOwnProperty.call(value, segment)) return
      value = value[segment]
    }
  }
  return typeof value === 'string' ? value : undefined
}

function validRequestPath(path: unknown): path is string {
  if (typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//')) return false
  const [pathname] = path.split('?')
  let decoded: string
  try {
    decoded = decodeURIComponent(pathname)
  } catch {
    return false
  }
  const parts = decoded.split('/')
  if (parts.some(part => part === '.' || part === '..')) return false
  if (parts[1]?.toLowerCase() === 'ui') return false
  return true
}

function buildAssetUrl(mount: WheelMount, asset: string) {
  const base = OpenAPI.BASE.replace(/\/$/, '')
  const encodedAsset = asset.split('/').map(encodeURIComponent).join('/')
  return `${base}/api/plugin/${encodeURIComponent(mount.pluginName)}/ui/${encodeURIComponent(mount.revision)}/${encodedAsset}`
}

export function usePluginUiRuntime(
  editor: () => PluginUiEditor,
  loader: (scriptUrl: string) => Promise<Component> = loadPluginPanelComponent
) {
  const { confirm } = useConfirm()
  const { getLocaleMessage, t, te } = useI18n()
  const status = ref<'loading' | 'ready' | 'error'>('loading')
  const loadedComponent = shallowRef<Component | null>(null)
  const panelContext = shallowRef<PluginPanelContext | null>(null)
  let teardown: (() => void) | undefined
  let generation = 0

  function stop() {
    generation++
    teardown?.()
    teardown = undefined
    loadedComponent.value = null
    panelContext.value = null
  }

  function fail() {
    stop()
    status.value = 'error'
  }

  function start(mount: WheelMount, target: PluginUiTarget) {
    stop()
    status.value = 'loading'
    const currentGen = ++generation
    const { pluginName, entry, activationId, pageId } = mount
    const base = OpenAPI.BASE.replace(/\/$/, '')
    const scope =
      target.kind === 'setup' ? 'script' : target.kind === 'notification' ? 'settings' : target.kind
    const tool = target.kind === 'tools'
    const opened = tool ? beginAnalyticsOperation('tool_panel_opened') : undefined
    const requests = new AbortController()
    const eventSubscriptions = new Set<string>()
    const { configUid } = target
    const configListeners = new Set<(rev: number) => void>()
    const desktopListeners = new Set<(id: unknown) => void>()
    const leaveGuards = new Map<PluginPanelLeaveGuard, boolean>()
    let active = true
    const writable = () => active && !editor().locked

    async function openConfirm(
      options: Parameters<PluginPanelContext['confirm']>[0],
      signal: AbortSignal,
      guardScoped = false
    ) {
      if (guardScoped && signal.aborted) return { confirmed: false }
      const current = editor()
      if (!writable() || current.busy) throw new Error(current.busy ? 'busy' : 'read_only')
      if (guardScoped) {
        await window.electronAPI?.windowFocus?.()
        if (!writable() || signal.aborted) return { confirmed: false }
      }
      const confirmed = await confirm({
        signal,
        title: options.title ?? pluginName,
        description: options.message,
        ...(options.confirmText !== undefined && { okText: options.confirmText }),
        ...(options.cancelText !== undefined && { cancelText: options.cancelText }),
        tone: options.danger ? 'danger' : 'info',
      })
      return { confirmed: writable() && !signal.aborted && confirmed }
    }

    async function runBeforeLeave(
      deadline = Date.now() + PLUGIN_BEFORE_LEAVE_TIMEOUT_MS,
      signal?: AbortSignal,
      scope: 'checkpoint' | 'leave' | 'all' = 'all'
    ) {
      if (!active || signal?.aborted) return false
      for (const [guard, checkpoint] of [...leaveGuards]) {
        if (scope !== 'all' && checkpoint !== (scope === 'checkpoint')) continue
        if (signal?.aborted) return false
        if (!active || !leaveGuards.has(guard)) continue
        const remainingMs = deadline - Date.now()
        if (remainingMs <= 0) {
          console.error('[usePluginUiRuntime] 插件离页守卫总耗时超时:', pluginName, pageId)
          editor().notify('error', t('core.plugins.editorGuardTimeout'))
          return false
        }
        const guardAbort = new AbortController()
        const leaveContext: PluginPanelLeaveContext = {
          signal: guardAbort.signal,
          confirm: options => openConfirm(options, guardAbort.signal, true),
        }
        const allowed = await new Promise<boolean>(resolve => {
          let settled = false
          const finish = (allowed: boolean) => {
            if (settled) return
            settled = true
            clearTimeout(timer)
            requests.signal.removeEventListener('abort', onTeardown)
            signal?.removeEventListener('abort', onCancel)
            guardAbort.abort()
            resolve(active && !signal?.aborted && allowed !== false)
          }
          const onTeardown = () => finish(false)
          const onCancel = () => finish(false)
          const fallback = (error: unknown, timeout = false) => {
            if (settled) return
            console.error('[usePluginUiRuntime] 插件离页守卫失败:', pluginName, pageId, error)
            editor().notify(
              'error',
              t(timeout ? 'core.plugins.editorGuardTimeout' : 'core.plugins.editorGuardFailed')
            )
            finish(false)
          }
          const timer = setTimeout(() => {
            fallback(new Error('插件离页守卫超时'), true)
          }, remainingMs)
          requests.signal.addEventListener('abort', onTeardown, { once: true })
          signal?.addEventListener('abort', onCancel, { once: true })
          void Promise.resolve()
            .then(() =>
              active && !signal?.aborted && leaveGuards.has(guard)
                ? guard(leaveContext)
                : !signal?.aborted
            )
            .then(finish, fallback)
        })
        if (signal?.aborted) return false
        if (!allowed) return false
      }
      return true
    }

    const currentEditor = editor()
    const offBeforeLeave =
      typeof currentEditor.registerBeforeLeave === 'function'
        ? currentEditor.registerBeforeLeave(runBeforeLeave)
        : undefined

    const offDesktop = tool
      ? window.electronAPI?.onDesktopSessionConnectionChanged?.(id => {
          for (const listener of desktopListeners) listener(id)
        })
      : undefined

    const releaseStyles = acquirePluginStyles(
      (mount.styles ?? []).map(style => buildAssetUrl(mount, style))
    )

    const stopRevisionWatch = watch(
      () => editor().configRevision,
      rev => {
        for (const listener of configListeners) listener(rev)
      }
    )

    teardown = () => {
      active = false
      requests.abort()
      offBeforeLeave?.()
      leaveGuards.clear()
      stopRevisionWatch()
      offDesktop?.()
      for (const id of eventSubscriptions) unsubscribe(id)
      eventSubscriptions.clear()
      configListeners.clear()
      desktopListeners.clear()
      releaseStyles()
      opened?.finish({ outcome: 'cancelled' })
    }

    const readOnly = (): PluginUiSaveResult => ({
      ok: false,
      code: 'read_only',
      message: '配置已锁定',
    })

    function hintFor(group: string, field: string, allowSecret = false) {
      return editor()
        .groups.find(item => item.name === group)
        ?.hints.find(
          hint =>
            hint.field && hint.field === field && !hint.masked && (allowSecret || !hint.secret)
        )
    }

    function translate(keys: TranslationKey[]) {
      const { locale } = editor()
      const namespace = `plugins.${pluginName}.config`
      const resolver = createDeclarativeI18n(t, te, locale, namespace, scope)
      const templates = createDeclarativeI18n(
        (path, named, options) => {
          const source = readTranslationTemplate(getLocaleMessage(options.locale), path)
          const placeholders = Object.fromEntries(
            Array.from(source?.matchAll(/\{([a-zA-Z_]\w*)\}/g) ?? [], ([value, name]) => [
              name,
              value,
            ])
          )
          return t(path, { ...placeholders, ...named }, options)
        },
        te,
        locale,
        namespace,
        scope
      )
      const messages = Object.fromEntries(
        keys.flatMap(item => {
          const { key, params } = typeof item === 'string' ? { key: item } : item
          const message = key.startsWith('panel.')
            ? (params === undefined ? templates : resolver).panel(key, params)
            : resolver.config(key, params)
          return message === undefined ? [] : [[key, message]]
        })
      )
      return { locale, revision: i18nRevision.value, messages }
    }

    async function doRequest(
      rawMethod: string,
      path: string,
      body?: unknown,
      localTool = false
    ): Promise<PluginPanelRequestResult> {
      const method = rawMethod.toUpperCase()
      if (
        !requestMethods.has(method) ||
        !validRequestPath(path) ||
        (method === 'GET' && body !== undefined) ||
        hostPluginNamespaces.has(pluginName)
      ) {
        throw new Error('invalid_params')
      }
      if (method !== 'GET' && method !== 'POST' && !writable()) throw new Error('read_only')

      const setupOperation =
        method === 'POST' && path === '/config/create-recommended'
          ? ({ operation_kind: 'template', engine_kind: 'unknown' } as const)
          : method === 'GET' && path.split('?')[0] === '/discover'
            ? ({ operation_kind: 'discover_path', engine_kind: 'unknown' } as const)
            : pageId === 'installation' &&
                method === 'POST' &&
                path === '/update' &&
                isRecord(body) &&
                (body.engine === 'M7A' || body.engine === 'SRA') &&
                (body.action === 'check' || body.action === 'apply')
              ? ({
                  operation_kind: body.action === 'check' ? 'update_check' : 'update',
                  engine_kind: body.engine,
                  action: body.action,
                } as const)
              : pageId === 'account' && method === 'POST' && path === '/cloud-login'
                ? ({ operation_kind: 'login', engine_kind: 'unknown' } as const)
                : null
      const setupEvent = setupOperation ? beginAnalyticsOperation('adapter_setup_finished') : null
      let setupOutcome: ReturnType<typeof adapterUpdateOutcome> = 'unknown'
      let found = false
      let outcome: ReturnType<typeof apiOutcome> | 'unknown' = 'unknown'

      try {
        let proof: string | null | undefined
        if (pluginName === 'hsr_adapter' && path === '/install-engine') {
          if (
            pageId !== 'installation' ||
            target.kind !== 'script' ||
            !target.scriptId ||
            !isRecord(body) ||
            !['M7A', 'SRA'].includes(String(body.engine)) ||
            method !== 'POST' ||
            !writable() ||
            document.hidden
          ) {
            throw new Error('unavailable')
          }
          proof = await window.electronAPI?.authorizeLocalTool?.(
            base,
            pluginName,
            activationId,
            `installation:${target.scriptId}:${body.engine}:${body.automatic === true ? 'automatic' : 'manual'}`
          )
          if (!proof || !writable() || document.hidden) throw new Error('local_tool_unavailable')
        } else if (localTool) {
          if (!tool || document.hidden) throw new Error('local_tool_unavailable')
          proof = await window.electronAPI?.authorizeLocalTool?.(
            base,
            pluginName,
            activationId,
            pageId
          )
          if (!proof || !active || document.hidden) throw new Error('local_tool_unavailable')
        }

        const response = await fetch(
          `${base}/api/plugin/${encodeURIComponent(pluginName)}${path}`,
          {
            method,
            redirect: 'error',
            headers: {
              ...(proof && { 'X-MAS-Local-Tool': proof }),
              'X-Plugin-Ui-Provider': pluginName,
              'X-Plugin-Ui-Activation': activationId,
              'X-Plugin-Ui-Page': pageId,
              ...(target.scriptId && { 'X-Plugin-Ui-Script': target.scriptId }),
              ...(target.userId && { 'X-Plugin-Ui-User': target.userId }),
              ...(body !== undefined && { 'Content-Type': 'application/json' }),
            },
            signal: requests.signal,
            ...(proof && { cache: 'no-store' as RequestCache }),
            body: body === undefined ? undefined : JSON.stringify(body),
          }
        )
        const text = await response.text()
        let data: unknown
        try {
          data = JSON.parse(text)
        } catch {
          data = text
        }
        if (isRecord(data) && typeof data.code === 'number') {
          outcome = apiOutcome({ code: data.code })
          if (
            setupOperation &&
            (setupOperation.operation_kind === 'update_check' ||
              setupOperation.operation_kind === 'update')
          ) {
            const result = isRecord(data.data) ? data.data : {}
            setupOutcome = adapterUpdateOutcome(
              {
                code: data.code,
                data: {
                  checked: result.checked === true,
                  updated: result.updated === true,
                  update_available: result.update_available === true,
                },
              },
              setupOperation.action
            )
          } else if (setupOperation?.operation_kind === 'login') {
            const loggedIn = isRecord(data.data) ? data.data.logged_in : undefined
            setupOutcome =
              data.code !== 200
                ? apiOutcome({ code: data.code })
                : loggedIn === true
                  ? 'success'
                  : loggedIn === false
                    ? 'failure'
                    : 'unknown'
          }
        }
        found = isRecord(data) && Array.isArray(data.data) && data.data.length > 0
        return { ok: response.ok, status: response.status, data }
      } finally {
        if (setupEvent && setupOperation) {
          setupEvent.finish({
            script_type: analyticsScriptType(
              editor().scriptType ?? getAnalyticsScriptType(target.scriptId ?? '')
            ),
            operation_kind: setupOperation.operation_kind,
            engine_kind: setupOperation.engine_kind,
            outcome:
              setupOperation.operation_kind === 'template'
                ? outcome
                : setupOperation.operation_kind === 'discover_path'
                  ? outcome === 'success'
                    ? found
                      ? 'success'
                      : 'not_found'
                    : 'unknown'
                  : setupOutcome,
          })
        }
      }
    }

    const staleConfig = (): PluginUiSaveResult => ({
      ok: false,
      code: 'stale_config',
      message: '配置已刷新，已放弃过期保存',
    })

    const writeConfig = async (
      changes: PluginUiChange[],
      phase: 'draft' | 'commit' | 'checkpoint' = 'commit'
    ): Promise<PluginUiSaveResult> => {
      if (!writable()) return readOnly()
      const current = editor()
      const initialRevision = current.configRevision
      if (current.waitForRead && (!current.checkpoint || phase === 'commit')) {
        // values 是原地更新的草稿。回读只改变无关字段时，允许按最新权限继续提交。
        const before = changes.map(({ group, field }) => current.values[group]?.[field])
        await current.waitForRead()
        await nextTick()
        const latest = editor()
        if (!writable()) return readOnly()
        const changed = current.checkpoint
          ? changes.some(
              ({ group, field }, i) => !sameValue(before[i], latest.values[group]?.[field])
            )
          : latest.configRevision !== initialRevision
        if (changed) return staleConfig()
      }
      const writer = editor()
      for (const change of changes) {
        const hint = hintFor(change.group, change.field, true)
        if (!hint?.editable || (hint.secret && typeof change.value !== 'string')) {
          return { ok: false, code: 'invalid_changes', message: '无效的配置变更' }
        }
      }
      const result =
        phase === 'checkpoint'
          ? await writer.save(changes, true, requests.signal)
          : await writer.save(changes, phase === 'commit')
      // 编辑器由宿主组件通过 props 传入，等回读版本传到面板后再结算队列。
      await nextTick()
      if (result.ok && result.readbackRevision !== undefined) {
        // 回读归属供宿主队列使用，保留面板 SDK 的公开结果结构。
        return Object.defineProperty({ ok: true as const }, 'readbackRevision', {
          value: result.readbackRevision,
        })
      }
      return result
    }

    // 授权能力只发给宿主确认的通用脚本编辑页，不接受插件自行构造的面板身份。
    const canShare =
      pluginName === 'general_adapter' &&
      pageId === 'script' &&
      target.kind === 'script' &&
      !!target.scriptId
    const context: PluginPanelContext = {
      ...(canShare && {
        shareAuthorization: useShareAuthorization({
          canAccess: () => writable() && !editor().busy && generation === currentGen,
          signal: requests.signal,
        }),
      }),
      mount,
      target,
      surface: target.kind,
      locale: computed(() => editor().locale),
      locked: computed(() => editor().locked),
      busy: computed(() => editor().busy),
      values: computed(() => editor().values),
      fieldErrors: computed(() => editor().fieldErrors ?? {}),
      groups: computed(() => editor().groups),
      configRevision: computed(() => editor().configRevision),
      scriptName: computed(() => editor().scriptName ?? ''),
      scriptType: computed(() => editor().scriptType ?? ''),
      hasBackupTargets: computed(() => Boolean(editor().hasBackupTargets)),
      nativeSessionActive: computed(() => Boolean(editor().nativeSessionActive)),
      nativeSessionLoading: computed(() => Boolean(editor().nativeSessionLoading)),
      translate,
      t(key, params) {
        const result = translate([params === undefined ? key : { key, params }])
        return result.messages[key] ?? key
      },
      request: (method, path, body) => doRequest(method, path, body, false),
      ...(currentEditor.checkpoint && {
        async checkpoint() {
          if (!writable()) return false
          const ok = await editor().checkpoint?.(requests.signal)
          await nextTick()
          return !!ok && writable()
        },
      }),
      ...(offBeforeLeave && {
        registerBeforeLeave(guard: PluginPanelLeaveGuard, options?: { checkpoint?: boolean }) {
          if (!active || typeof guard !== 'function') return () => {}
          leaveGuards.set(guard, options?.checkpoint === true)
          const unregister = () => {
            leaveGuards.delete(guard)
          }
          if (getCurrentScope()) onScopeDispose(unregister)
          return unregister
        },
      }),
      ...(tool && {
        requestLocal: (method: string, path: string, body?: unknown) =>
          doRequest(method, path, body, true),
        showDesktopSession: () => {
          if (document.hidden) return false
          window.electronAPI?.desktopSessionShowPreview?.()
          return true
        },
        onDesktopSessionChange: (listener: (id: unknown) => void) => {
          desktopListeners.add(listener)
          return () => desktopListeners.delete(listener)
        },
      }),
      async saveConfig(changes, phase = 'commit') {
        if (!writable()) return readOnly()
        const submitted = changes.map(({ group, field, value }) => ({ group, field, value }))
        // 会话草稿同步写入宿主内存。正式提交和旧容器保留原有的 FIFO 语义。
        if (phase === 'draft' && editor().checkpoint) return writeConfig(submitted, phase)
        // 回读和异步编辑都可能替换待提交的草稿，后者不改变回读版本。
        const current = editor()
        const pending = current.checkpoint
          ? submitted.filter(({ group, field, value }) =>
              sameValue(current.values[group]?.[field], value)
            )
          : []
        return enqueue(async () => {
          const latest = editor().values
          if (pending.some(({ group, field, value }) => !sameValue(latest[group]?.[field], value)))
            return staleConfig()
          return write(submitted, phase)
        })
      },
      async runAction(group, field) {
        const current = editor()
        if (!writable() || current.busy) throw new Error(current.busy ? 'busy' : 'read_only')
        const hint = hintFor(group, field)
        if (hint?.editable !== true || hint.state !== TriggerUiState.IDLE) {
          throw new Error('invalid_action')
        }
        const canRun = () => {
          const latest = hintFor(group, field)
          return writable() && latest?.editable === true && latest.state === TriggerUiState.IDLE
        }
        return current.runAction(group, hint, canRun)
      },
      async pickPath(options) {
        const current = editor()
        if (!writable() || current.busy) throw new Error(current.busy ? 'busy' : 'read_only')
        const api = window.electronAPI
        if (
          isBrowserDevelopment() ||
          !(options.mode === 'file' ? api?.selectFile : api?.selectFolder)
        ) {
          return { ok: false, code: 'unavailable' }
        }
        const dialogOptions = { title: options.title, defaultPath: options.defaultPath }
        const path =
          options.mode === 'file'
            ? (await api.selectFile(options.filters, dialogOptions))[0]
            : await api.selectFolder(dialogOptions)
        if (!writable()) throw new Error('read_only')
        return { cancelled: !path, path: path ?? null }
      },
      confirm(options) {
        return openConfirm(options, requests.signal)
      },
      notify(severity, message) {
        if (!severities.includes(severity) || !message.trim()) return
        editor().notify(severity, message)
      },
      openPage(targetPageId, query) {
        if (!targetPageId.trim()) return
        editor().openPage?.(targetPageId, query)
      },
      back() {
        editor().back?.()
      },
      openExternal(url) {
        if (!/^(https?:\/\/|mailto:)/i.test(url)) return
        void openExternalUrl(url)
      },
      openScriptSettings() {
        editor().openScriptSettings?.()
      },
      async startNativeSession(operation: ConfigOperation = 'config', day?: string) {
        if (!writable()) throw new Error('read_only')
        await editor().startNativeSession?.(operation, day)
      },
      openRestoreModal() {
        editor().openRestoreModal?.()
      },
      onEvent<T extends object>(event: string, listener: (payload: T) => void) {
        if (!event.trim()) throw new Error('事件名不能为空')
        if (!active) return () => {}
        // 使用挂载时捕获的身份。切换配置或重载后，旧面板不能接收新实例的事件。
        const id = subscribe({ id: WS_ID_PLUGIN, type: WS_PLUGIN_EVENT }, ({ data }) => {
          if (
            active &&
            data.pluginName === pluginName &&
            data.activationId === activationId &&
            data.event === event &&
            (data.configUid === null || data.configUid === configUid)
          ) {
            return listener(data.payload as T)
          }
        })
        eventSubscriptions.add(id)
        const off = () => {
          if (eventSubscriptions.delete(id)) unsubscribe(id)
        }
        if (getCurrentScope()) onScopeDispose(off)
        return off
      },
      onConfigReloaded(listener) {
        configListeners.add(listener)
        return () => configListeners.delete(listener)
      },
    }

    const { write, enqueue } = registerPanelWriter(
      context,
      writeConfig,
      currentEditor.enqueueCommit,
      // 整页提交由编辑器收齐草稿后入队。这里提前入队会让检查点等待自身。
      currentEditor.checkpoint
        ? (changes, phase) => writeConfig(changes, phase === 'draft' ? 'draft' : 'checkpoint')
        : undefined
    )
    const scriptUrl = buildAssetUrl(mount, entry)
    void loader(scriptUrl).then(
      component => {
        if (!active || generation !== currentGen) return
        panelContext.value = context
        loadedComponent.value = component
        status.value = 'ready'
        opened?.finish({ outcome: 'success' })
      },
      err => {
        if (!active || generation !== currentGen) return
        console.error('[usePluginUiRuntime] 插件面板脚本加载失败:', scriptUrl, err)
        fail()
      }
    )
  }

  onScopeDispose(stop)
  return { status, loadedComponent, panelContext, start, stop, fail }
}
