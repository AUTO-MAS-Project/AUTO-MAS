import { subscribe, unsubscribe } from '@/core/websocket/subscriptions'
import { WS_ID_PLUGIN, WS_PLUGIN_EVENT } from '@/core/websocket/types'
import type { ConfigOperation } from '@/core/config/scriptConfig'
import {
  computed,
  getCurrentScope,
  nextTick,
  onScopeDispose,
  ref,
  shallowRef,
  watch,
  type Component,
} from 'vue'
import { useI18n } from 'vue-i18n'
import { beginAnalyticsOperation } from '@/core/telemetry/analytics'
import { useConfirm } from '@/shared/composables/useConfirm'
import { registerPanelWriter } from './panelWriter'
import { createDeclarativeI18n } from '@/plugin-panel/declarative/declarativeI18n'
import { i18nRevision } from '@/core/i18n'
import { isBrowserDevelopment } from '@/core/runtime/environment'
import { OpenAPI, PanelComponentArtifact, TriggerUiState } from '@/api'
import { sameValue } from '@/core/plugins/usePluginSettingsDraft'
import { openExternalUrl } from '@/core/runtime/openExternal'
import type { LayoutNode } from '../composition/layout'
import { defaultHostRegistry } from '../composition/hostBlocks'
import type { PanelRegistry } from '../composition/registry'
import { acquirePluginStyles, loadPluginPanelComponent } from './hostRuntime'
import { createPanelGuardRunner } from './panelGuards'
import { createPanelRequester } from './panelRequests'
import {
  PLUGIN_UI_SEVERITIES,
  type PluginPanelContext,
  type PluginPanelLeaveGuard,
  type PluginUiChange,
  type PluginUiEditor,
  type PluginUiSaveResult,
  type PluginUiTarget,
  type TranslationKey,
  type WheelMount,
} from '../contract'

export { PLUGIN_BEFORE_LEAVE_TIMEOUT_MS } from './panelGuards'
export type {
  GamePanelContext,
  PanelCoreContext,
  PanelSaveCapability,
  PluginEditorGuard,
  PluginPanelContext,
  PluginPanelLeaveContext,
  PluginPanelLeaveGuard,
  PluginPanelRequestResult,
  PluginUiChange,
  PluginUiEditor,
  PluginUiSaveResult,
  PluginUiSeverity,
  PluginUiTarget,
  ScriptEditorCapability,
  ToolCapability,
  TranslationKey,
  WheelMount,
} from '../contract'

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
  const layoutNodes = shallowRef<LayoutNode[] | null>(null)
  const failedComponents = shallowRef<Record<string, string>>({})
  const panelRegistry = shallowRef<PanelRegistry | null>(null)
  const panelContext = shallowRef<PluginPanelContext | null>(null)
  let teardown: (() => void) | undefined
  let generation = 0

  function stop() {
    generation++
    teardown?.()
    teardown = undefined
    loadedComponent.value = null
    layoutNodes.value = null
    failedComponents.value = {}
    panelRegistry.value = null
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
    let active = true
    const isActive = () => active
    const writable = () => active && !editor().locked

    const guards = createPanelGuardRunner({
      pluginName,
      pageId,
      signal: requests.signal,
      isActive,
      isWritable: writable,
      editor,
      confirm,
      translate: key => t(key),
    })

    const doRequest = createPanelRequester({
      base,
      pluginName,
      activationId,
      pageId,
      target,
      tool,
      signal: requests.signal,
      isActive,
      isWritable: writable,
      editor,
    })

    const currentEditor = editor()
    const offBeforeLeave =
      typeof currentEditor.registerBeforeLeave === 'function'
        ? currentEditor.registerBeforeLeave(guards.runBeforeLeave)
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
      guards.clear()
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

    const staleConfig = (): PluginUiSaveResult => ({
      ok: false,
      code: 'stale_config',
      message: '配置已刷新，已放弃过期保存',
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

    const context: PluginPanelContext = {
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
          const unregister = guards.register(guard, options)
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
      confirm: req => guards.openConfirm(req, requests.signal),
      notify(severity, message) {
        if (!PLUGIN_UI_SEVERITIES.includes(severity) || !message.trim()) return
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
      async startNativeSession(operation: ConfigOperation = 'config') {
        await editor().startNativeSession?.(operation)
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
    const registry = defaultHostRegistry.extend()
    const componentEntries = Object.entries(mount.components ?? {})
    const loadPanel = async () => {
      const compPrefix = `${pluginName}:`
      const componentErrors: Record<string, string> = {}
      const results = await Promise.allSettled(
        componentEntries.map(async ([name, artifact]) => {
          if (!name.startsWith(compPrefix) || name.length === compPrefix.length) {
            throw new Error(`Plugin component name must start with "${compPrefix}": ${name}`)
          }
          const component = await loader(buildAssetUrl(mount, artifact.entry))
          if (!active || generation !== currentGen) return
          if (artifact.kind === PanelComponentArtifact.kind.BLOCK) {
            registry.registerBlock(name, component)
          } else {
            registry.registerControl(name, component)
          }
        })
      )
      if (!active || generation !== currentGen) return
      for (const [index, result] of results.entries()) {
        if (result.status !== 'rejected') continue
        const [name] = componentEntries[index]
        console.error(`[usePluginUiRuntime] 插件组件加载失败: ${name}`, result.reason)
        // entry 整页模式仍按整体失败降级；layout 模式只隔离失败的单个组件槽位。
        if (entry) throw result.reason
        componentErrors[name] = String(result.reason)
      }
      if (entry) {
        const component = await loader(buildAssetUrl(mount, entry))
        if (!active || generation !== currentGen) return
        panelRegistry.value = registry
        panelContext.value = context
        failedComponents.value = {}
        layoutNodes.value = null
        loadedComponent.value = component
        status.value = 'ready'
        opened?.finish({ outcome: 'success' })
        return
      }
      if (!mount.layout?.length) {
        throw new Error('Plugin panel manifest must declare entry or non-empty layout')
      }
      panelRegistry.value = registry
      panelContext.value = context
      failedComponents.value = componentErrors
      loadedComponent.value = null
      layoutNodes.value = mount.layout
      status.value = 'ready'
      opened?.finish({ outcome: 'success' })
    }
    void loadPanel().catch(err => {
      if (!active || generation !== currentGen) return
      console.error('[usePluginUiRuntime] 插件面板脚本加载失败:', entry ?? mount.pageId, err)
      fail()
    })
  }

  onScopeDispose(stop)
  return {
    status,
    loadedComponent,
    layoutNodes,
    failedComponents,
    panelRegistry,
    panelContext,
    start,
    stop,
    fail,
  }
}
