// @vitest-environment vue-client
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { createSSRApp, defineComponent, h, nextTick, onServerPrefetch, ref } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import axios from 'axios'
import Antd, { message, Modal } from 'ant-design-vue'
import {
  BackgroundTaskState,
  BackupTargetHint,
  CancelablePromise,
  GetService,
  HostBlockName,
  Service,
  TaskMode,
  TaskStatusOut,
  TriggerUiState,
  type ConfigEntry_ui,
  type ConfigUpdateOut,
  type FrontendSurfaceMount,
  type OutBase,
  type TaskCreateOut,
} from '@/api'
import { editorView } from '../../../tests/declarativeEditorView'
import { deferred, fire } from '../../../tests/vueRenderer'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'
import type { ConfirmOptions } from '@/composables/useConfirm'
import * as confirmation from '@/composables/useConfirm'
import { cancelAppClose, prepareAppClose } from '@/composables/appCloseGuards'
import * as taskApi from '@/composables/useTaskApi'
import { disposeTaskRuntimeState } from '@/composables/useTaskRuntimeState'
import { genericEditorRoutes } from '@/router/scriptEditorRoutes'
import ConfigEditor from './ConfigEditor.vue'
import * as editorModule from './useDeclarativeConfigEditor'
import type { SettingsValues } from '@/composables/usePluginSettingsDraft'

vi.hoisted(() => {
  vi.stubGlobal(
    'window',
    Object.assign(new EventTarget(), {
      __AUTO_MAS_BROWSER_DEV_MODE__: true,
      setTimeout: (...args: Parameters<typeof setTimeout>) => setTimeout(...args),
      clearTimeout: (...args: Parameters<typeof clearTimeout>) => clearTimeout(...args),
      setInterval: (...args: Parameters<typeof setInterval>) => setInterval(...args),
      clearInterval: (...args: Parameters<typeof clearInterval>) => clearInterval(...args),
      electronAPI: {
        getLogger: () => ({ error: vi.fn(), warn: vi.fn() }),
        openFile: vi.fn(),
        windowFocus: vi.fn(),
      },
    })
  )
})
vi.mock('@/composables/useAudioPlayer', () => ({ useAudioPlayer: () => ({ playSound: vi.fn() }) }))
vi.mock('@/components/DocLink.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/blocks/internal/GameBindingFields.vue', () => ({
  default: { render: () => h('section', 'game_binding') },
}))
const wsHandlers = vi.hoisted(
  () =>
    new Map<
      string,
      {
        filter: { id?: string; type?: string }
        handler: (message: any) => void
      }
    >()
)
vi.mock('@/services/websocket/subscriptions', () => ({
  subscribe: vi.fn((filter, handler) => {
    const key = String(wsHandlers.size + 1)
    wsHandlers.set(key, { filter, handler })
    return key
  }),
  unsubscribe: vi.fn((key: string) => wsHandlers.delete(key)),
}))
vi.mock('@/services/websocket/connection', () => ({
  reconnectNow: vi.fn(),
  connectionState: () => ({ value: 'open' }),
  onConnected: () => () => {},
  onDisconnected: () => () => {},
  send: vi.fn(),
  request: vi.fn(),
  connectionInfo: vi.fn(),
}))
const hostRuntimeMock = vi.hoisted(() => ({
  load: vi.fn<(url: string) => Promise<unknown>>(),
  acquireStyles: vi.fn(() => vi.fn()),
}))
vi.mock('@/host/hostRuntime', () => ({
  loadPluginPanelComponent: hostRuntimeMock.load,
  acquirePluginStyles: hostRuntimeMock.acquireStyles,
}))
vi.mock('@/composables/useAppLifecycle', () => ({
  beginIntentionalBackendRestart: vi.fn(),
  endIntentionalBackendRestart: vi.fn(),
}))

const useEditor = editorModule.useDeclarativeConfigEditor
const namespace = 'plugins.demo15.config'
const masked = '__AUTO_MAS_CONFIG_MASKED__'
const planTables = [
  { key: 'tasks', columns: ['First', 'Second'], rows: ['Count'], transpose: true },
]
const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

beforeEach(() => {
  vi.spyOn(GetService, 'getTaskRuntimeSnapshotApiDispatchRuntimeSnapshotGet').mockResolvedValue({
    tasks: [],
  })
  vi.spyOn(GetService, 'getTaskFinishedSnapshotApiDispatchFinishedSnapshotGet').mockResolvedValue({
    tasks: [],
  })
  vi.spyOn(message, 'success').mockImplementation(vi.fn())
  vi.spyOn(message, 'error').mockImplementation(vi.fn())
  vi.spyOn(Service, 'getActiveConfigTriggersApiConfigTriggersActiveGet').mockResolvedValue({
    code: 200,
    data: [],
  })
  vi.spyOn(Service, 'getPluginRegistryApiPluginRegistryGetPost').mockResolvedValue({
    code: 200,
    order: [],
    data: {},
  })
  vi.spyOn(Service, 'getScriptLockApiScriptsLockPost').mockResolvedValue({
    code: 200,
    locked: false,
  })
})
afterEach(() => {
  disposeTaskRuntimeState()
  wsHandlers.clear()
  client.clear()
  vi.restoreAllMocks()
})

function detail(
  id: string,
  values: SettingsValues,
  hints: ConfigEntry_ui['hints'],
  tables: ConfigEntry_ui['tables'] = []
) {
  const document: SettingsValues & { ui: ConfigEntry_ui } = { ...values, ui: { hints, tables } }
  return {
    code: 200,
    index: [],
    data: { [id]: document },
    editor: { configUid: id, i18nNamespace: namespace },
  }
}

function nativeDetail(id: string, mode: 'config' | 'view', source = 'independent') {
  if (id === 's') {
    vi.mocked(Service.getPluginRegistryApiPluginRegistryGetPost).mockResolvedValue({
      code: 200,
      order: [{ uid: 'demo', type: 'PluginRecord' }],
      data: {
        demo: {
          uid: 'demo',
          providedScript: {
            scriptKey: 'Demo15',
            scriptConfigType: 'Demo15Config',
            userConfigType: 'Demo15UserConfig',
            supportsDesktopSession: false,
            hasAccountField: false,
            hasPasswordField: false,
            userConfigHints: { info: [{ field: 'mode', options: [{ value: 'shared' }] }] },
          },
        },
      },
    })
  }
  const supported_modes = [mode === 'view' ? TaskMode.SCRIPT_VIEW : TaskMode.SCRIPT_CONFIG]
  return detail(
    id,
    { info: { supported_modes, ...(id === 'u' && { mode: source }) } },
    {
      info: [
        { field: 'supported_modes', editable: false },
        ...(id === 'u'
          ? [
              {
                field: 'mode',
                component: 'select',
                editable: true,
                options: [{ value: 'shared' }, { value: 'independent' }, { value: 'native' }],
              },
            ]
          : []),
      ],
    }
  )
}

it.each([
  ['fallback', false],
  ['blocks', false],
  ['explicit', false],
  ['fallback', true],
  ['blocks', true],
  ['explicit', true],
] as const)('游戏绑定按分组声明的位置渲染且只显示一次：%s，倒序 %s', async (mode, reversed) => {
  const hints: NonNullable<ConfigEntry_ui['hints']> = {
    info: [{ field: 'name', component: 'input', editable: true }],
    game: [{ field: 'game_id', component: 'ref-select', editable: true }],
    notify: [{ field: 'enabled', component: 'switch', editable: true }],
  }
  const state = detail(
    'u',
    { info: { name: 'Account' }, game: { game_id: '-' }, notify: { enabled: true } },
    reversed ? { notify: hints.notify!, game: hints.game!, info: hints.info! } : hints
  )
  const orderedGroups = reversed ? ['notify', 'game', 'info'] : ['info', 'game', 'notify']
  const blocks =
    mode === 'explicit'
      ? [
          { kind: 'declarative' as const, groups: [orderedGroups[0]!] },
          { kind: 'host' as const, name: HostBlockName.GAME_BINDING },
          { kind: 'declarative' as const, groups: [orderedGroups[2]!] },
        ]
      : mode === 'blocks'
        ? [{ kind: 'declarative' as const, groups: orderedGroups }]
        : undefined
  vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue({
    ...state,
    editor: { ...state.editor, ...(blocks && { blocks }) },
  })
  const view = await editorView('/scripts/s/users/u/edit/plugin/Demo15', client)
  view.mount()
  try {
    await vi.waitFor(() => expect(view.find('input')).toBeDefined())
    const text = view.text()
    expect(text.match(/game_binding/g)).toHaveLength(1)
    expect(text.indexOf('info')).toBeGreaterThanOrEqual(0)
    expect(text.indexOf('notify')).toBeGreaterThanOrEqual(0)
    expect(text.indexOf(orderedGroups[0]!)).toBeLessThan(text.indexOf('game_binding'))
    expect(text.indexOf('game_binding')).toBeLessThan(text.indexOf(orderedGroups[2]!))
  } finally {
    view.app.unmount()
  }
})

it('页头声明的触发器只显示一次，点击仍使用配置触发器接口', async () => {
  const state = detail(
    's',
    { info: { name: 'Account' } },
    {
      action: [
        {
          field: 'open_folder',
          component: 'button',
          description: 'Open folder',
          editable: true,
          action_ref: '@header',
        },
      ],
    }
  )
  vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(state)
  const submit = vi
    .spyOn(Service, 'writeConfigTriggerApiConfigTriggersWritePost')
    .mockResolvedValue({ code: 200, data: 'header-task' })
  vi.spyOn(Service, 'getConfigTriggerResultApiConfigTriggersResultPost').mockResolvedValue({
    code: 200,
    data: { state: BackgroundTaskState.SUCCEEDED },
  })
  const view = await editorView('/scripts/s/edit/plugin/Demo15', client)
  view.mount()
  try {
    await vi.waitFor(() => expect(view.find('button', 'Open folder')).toBeDefined())
    expect(
      view.all().filter(node => node.tag === 'button' && view.text(node) === 'Open folder')
    ).toHaveLength(1)
    expect(view.all().some(node => node.tag === 'nav')).toBe(false)
    await view.click('Open folder')
    await vi.waitFor(() =>
      expect(submit).toHaveBeenCalledWith({
        configUid: 's',
        group: 'action',
        field: 'open_folder',
        value: true,
      })
    )
  } finally {
    view.app.unmount()
  }
})

function mockNativeTask(taskId: string) {
  const start = vi
    .spyOn(Service, 'addTaskApiDispatchStartPost')
    .mockResolvedValue({ code: 200, taskId })
  vi.spyOn(GetService, 'getTaskStatusApiDispatchTaskTaskIdGet').mockResolvedValue({
    code: 200,
    taskId,
    status: TaskStatusOut.status.RUNNING,
  })
  return start
}

async function render(
  path: string,
  prepare?: (editor: ReturnType<typeof useEditor>) => Promise<void>
) {
  // SSR 在首次绘制前等详情请求完成，表单、路由、草稿和保存均走实际页面。
  let currentEditor!: ReturnType<typeof useEditor>
  vi.spyOn(editorModule, 'useDeclarativeConfigEditor').mockImplementation(target => {
    const editor = useEditor(target)
    currentEditor = editor
    onServerPrefetch(async () => {
      await editor.reload()
      await prepare?.(editor)
    })
    return editor
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      ...genericEditorRoutes,
      { path: '/plan', component: ConfigEditor, props: { mode: 'plan', planId: 'p' } },
      { path: '/scripts', name: 'Scripts', component: { render: () => null } },
    ],
  })
  await router.push(path)
  const app = createSSRApp(() => h(RouterView))
  app.use(router).use(Antd).use(VueQueryPlugin, { queryClient: client })
  app.use(
    createI18n({
      legacy: false,
      locale: 'en',
      missingWarn: false,
      fallbackWarn: false,
      messages: {
        en: {
          plugins: {
            demo15: {
              config: { run: { Retries: { label: 'Retry count' } }, tasks: { label: 'Tasks' } },
            },
          },
        },
      },
    })
  )
  const edit = new Map<unknown, (value: unknown) => void>()
  const commit: Array<() => void> = []
  app.mixin({
    created() {
      if (this.$options.__name === 'DeclarativeControl') {
        edit.set(this.$props.modelValue, value => {
          this.$emit('update:modelValue', value)
          commit.push(() => this.$emit('blur'))
        })
      }
    },
  })
  const html = await renderToString(app)
  async function save() {
    commit.splice(0).forEach(submit => submit())
    await vi.waitFor(() => expect(currentEditor.draft.dirtyCount.value).toBe(0))
    expect(message.success).not.toHaveBeenCalled()
  }
  return { html, edit, save }
}

describe('Demo15 配置编辑器', () => {
  const scriptPath = '/scripts/s/edit/plugin/Demo15'
  const userPath = '/scripts/s/users/u/edit/plugin/Demo15'

  it('配置文件来源分组标题右侧的配置目录操作走触发器，不再查询路径或调用 Electron', async () => {
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue(
      detail(
        'u',
        { info: { name: 'Account', mode: 'independent' } },
        {
          info: [
            { field: 'name' },
            {
              field: 'mode',
              component: 'select',
              editable: true,
              options: [{ value: 'independent' }],
            },
          ],
          action: [
            {
              field: 'open_config_folder',
              component: 'button',
              description: 'Open config folder',
              editable: true,
              action_ref: '@config_source',
            },
          ],
        }
      )
    )
    const folder = 'C:/fixture/config/account'
    const getFolder = vi
      .spyOn(Service, 'getUserConfigDirApiScriptsUserConfigDirPost')
      .mockResolvedValue({ code: 200, path: folder })
    const openFile = vi.spyOn(window.electronAPI, 'openFile').mockResolvedValue({ success: true })
    const submit = vi
      .spyOn(Service, 'writeConfigTriggerApiConfigTriggersWritePost')
      .mockResolvedValue({ code: 200, data: 'folder-task' })
    vi.spyOn(Service, 'getConfigTriggerResultApiConfigTriggersResultPost').mockResolvedValue({
      code: 200,
      data: { state: BackgroundTaskState.SUCCEEDED },
    })

    const view = await editorView(userPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('button', 'Open config folder')).toBeDefined())
      const title = view
        .all()
        .find(
          node =>
            node.props.class === 'ui-section-card-actions' &&
            view.text(node).includes('Open config folder')
        )
      expect(view.text(title!.parent!)).toContain('core.edit.configurationSource')
      expect(view.text(view.find('header')!)).not.toContain('Open config folder')
      await view.click('Open config folder')
      await vi.waitFor(() =>
        expect(submit).toHaveBeenCalledWith({
          configUid: 'u',
          group: 'action',
          field: 'open_config_folder',
          value: true,
        })
      )
      expect(getFolder).not.toHaveBeenCalled()
      expect(openFile).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
    }
  })

  const wheel = {
    pageId: 'plan',
    pluginName: 'demo15',
    revision: 'r1',
    activationId: 'activation',
    artifacts: {
      'qt-quick': { entry: 'plan.qml', panelApi: 1 },
      web: { entry: 'plan.js', panelApi: 2, styles: ['plan.css'] },
    },
  }

  it('插件账号页保留宿主操作入口，按需展开配置恢复', async () => {
    const panelMock = mockPanelComponent()
    const user = nativeDetail('u', 'config')
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue({
      ...user,
      editor: {
        ...user.editor,
        frontendSurfaces: { user: wheel },
        backupTargets: [{ key: 'archive', kind: BackupTargetHint.kind.USER }],
      },
    })
    vi.spyOn(Service, 'ensureConfigBackupApiApiScriptsBackupEnsurePost').mockResolvedValue({
      code: 200,
      created: false,
      time: '',
    })
    vi.spyOn(Service, 'listConfigBackupsApiApiScriptsBackupListGet').mockResolvedValue({
      code: 200,
      data: [],
    })
    const view = await editorView(userPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
      expect(panelMock.getPanel()!.values.value.info?.supported_modes).toEqual([
        TaskMode.SCRIPT_CONFIG,
      ])
      expect(
        panelMock.getPanel()!.groups.value.find(group => group.name === 'action')
      ).toBeUndefined()
      expect(view.find('button', 'core.edit.openConfigWindow')).toBeUndefined()
      expect(view.find('button', 'core.edit.accountScriptConfig')).toBeDefined()
      const section = view
        .all()
        .find(node => String(node.props.class).includes('config-restore-group'))!
      const toggle = view.all(section).find(node => node.tag === 'button')!
      const body = view.all(section).find(node => node.props.class === 'ui-section-card-body')!
      const scrollIntoView = vi.fn(() => expect(body.style.display).not.toBe('none'))
      Object.assign(section.parent!, { scrollIntoView })
      expect(toggle.props['aria-expanded']).toBe(false)
      expect(body.style.display).toBe('none')
      panelMock.getPanel()!.openRestoreModal()
      await nextTick()
      expect(toggle.props['aria-expanded']).toBe(true)
      expect(body.style.display).not.toBe('none')
      expect(scrollIntoView).toHaveBeenCalledOnce()
      await fire(toggle, 'onClick')
      expect(toggle.props['aria-expanded']).toBe(false)
    } finally {
      view.app.unmount()
    }
  })

  it('从插件正文打开托管设置并经子页返回来源账号，页头不再预置此按钮', async () => {
    const panelMock = mockPanelComponent()
    const user = detail('u', { info: { name: 'Account' } }, {})
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue({
      ...user,
      editor: { ...user.editor, frontendSurfaces: { user: wheel } },
    })
    const script = detail(
      's',
      { info: { name: 'Script' } },
      {
        info: [{ field: 'name', editable: true }],
      }
    )
    const subPage = { ...wheel, pageId: 'extra' }
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...script,
      editor: {
        ...script.editor,
        frontendSurfaces: { script: wheel },
        extraPages: { extra: subPage },
      },
    })
    const confirm = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    vi.spyOn(confirmation, 'useConfirm').mockReturnValue({ confirm, alert: vi.fn() })
    const view = await editorView(userPath, client)
    view.mount()
    const expectPath = (path: string) =>
      vi.waitFor(() => expect(view.router.currentRoute.value.path).toBe(path))
    const panel = (mode: string, pageId = wheel.pageId) =>
      vi.waitFor(() => {
        const current = panelMock.getPanel()
        expect(current?.target.kind).toBe(mode)
        expect(current?.mount.pageId).toBe(pageId)
        return current!
      })
    try {
      const accountPanel = await panel('user')
      expect(view.find('button', 'core.edit.editScriptSettings')).toBeUndefined()
      accountPanel.openScriptSettings()
      await expectPath(scriptPath)
      const mainPanel = await panel('script')
      mainPanel.openPage('extra')
      await expectPath(`${scriptPath}/page/extra`)
      const extraPanel = await panel('script', 'extra')
      extraPanel.back()
      await expectPath(scriptPath)
      const scriptPanel = await panel('script')
      expect(
        await scriptPanel.saveConfig([{ group: 'info', field: 'name', value: 'Draft' }], 'draft')
      ).toEqual({ ok: true })
      await view.click('core.comp.back')
      await vi.waitFor(() => expect(confirm).toHaveBeenCalledOnce())
      await expectPath(scriptPath)
      await view.click('core.comp.back')
      await expectPath(userPath)
      expect(confirm).toHaveBeenCalledTimes(2)
      await panel('user')
    } finally {
      view.app.unmount()
    }
  })

  it('直接进入托管设置时返回列表', async () => {
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(detail('s', {}, {}))
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await view.click('core.comp.back')
      await vi.waitFor(() => expect(view.router.currentRoute.value.name).toBe('Scripts'))
    } finally {
      view.app.unmount()
    }
  })

  function mockPanelComponent(onMount?: (panel: PluginPanelContext) => void) {
    let latestPanel: PluginPanelContext | null = null
    const broken = ref(false)
    const component = defineComponent({
      props: { panel: { type: Object, required: true } },
      setup(props) {
        const panel = props.panel as PluginPanelContext
        latestPanel = panel
        onMount?.(panel)
        return () => {
          if (broken.value) throw new Error('panel crashed')
          return h('article', { 'data-plugin-panel': panel.mount.pageId }, panel.mount.pageId)
        }
      },
    })
    hostRuntimeMock.load.mockResolvedValue(component)
    return {
      getPanel: () => latestPanel,
      crash: async () => {
        broken.value = true
        await nextTick()
      },
    }
  }

  it('切换账号先执行插件守卫，拦截时保留路由、草稿和面板', async () => {
    const panelMock = mockPanelComponent()
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockImplementation(({ userId }) => {
      const state = detail(
        userId!,
        { info: { name: 'Account' } },
        {
          info: [{ field: 'name', editable: true }],
        }
      )
      return new CancelablePromise(resolve =>
        resolve({ ...state, editor: { ...state.editor, frontendSurfaces: { user: wheel } } })
      )
    })
    const modal = vi.spyOn(Modal, 'confirm').mockImplementation(() => ({
      destroy: vi.fn(),
      update: vi.fn(),
    }))
    const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => Response.json({}))
    const view = await editorView(userPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
      const panel = panelMock.getPanel()!
      await panel.saveConfig([{ group: 'info', field: 'name', value: 'Draft' }], 'draft')
      let allow = false
      panel.registerBeforeLeave!(async () => {
        await panel.request('GET', '/probe')
        return allow
      })
      const nextAccount = '/scripts/s/users/u2/edit/plugin/Demo15'
      await view.router.push(nextAccount)
      expect(view.router.currentRoute.value.path).toBe(userPath)
      expect(panelMock.getPanel()).toBe(panel)
      expect(panel.values.value.info?.name).toBe('Draft')
      expect(fetch.mock.lastCall?.[1]?.signal?.aborted).toBe(false)
      expect(modal).not.toHaveBeenCalled()
      await view.router.push('/scripts')
      expect(view.router.currentRoute.value.path).toBe(userPath)
      expect(modal).not.toHaveBeenCalled()

      allow = true
      const switching = view.router.push(nextAccount)
      await vi.waitFor(() => expect(modal).toHaveBeenCalledOnce())
      await modal.mock.lastCall![0].onOk!()
      await switching
      expect(view.router.currentRoute.value.path).toBe(nextAccount)
      await vi.waitFor(() => expect(panelMock.getPanel()?.target.userId).toBe('u2'))
    } finally {
      view.app.unmount()
    }
  })

  it('守卫请求超时后继续编辑，迟到请求不再弹旧确认框且正常点击仍可确认', async () => {
    const panelMock = mockPanelComponent()
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockImplementation(({ userId }) => {
      const state = detail(
        userId!,
        { info: { name: 'Account' } },
        {
          info: [{ field: 'name', editable: true }],
        }
      )
      return new CancelablePromise(resolve =>
        resolve({ ...state, editor: { ...state.editor, frontendSurfaces: { user: wheel } } })
      )
    })
    const modal = vi.spyOn(Modal, 'confirm').mockImplementation(() => ({
      destroy: vi.fn(),
      update: vi.fn(),
    }))
    const slowRequest = deferred<Response>()
    const fetch = vi.spyOn(globalThis, 'fetch').mockReturnValueOnce(slowRequest.promise)
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    const view = await editorView(userPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
      const panel = panelMock.getPanel()!
      await panel.saveConfig([{ group: 'info', field: 'name', value: 'Draft' }], 'draft')

      let guardSignal: AbortSignal | undefined
      let lateConfirmResult: Promise<{ confirmed: boolean }> | undefined
      panel.registerBeforeLeave!(async ({ signal, confirm }) => {
        guardSignal = signal
        await panel.request('POST', '/flush')
        lateConfirmResult = confirm({ message: 'stale leave confirm' })
        return (await lateConfirmResult).confirmed
      })

      vi.useFakeTimers()
      const switching = view.router.push('/scripts/s/users/u2/edit/plugin/Demo15')
      await vi.advanceTimersByTimeAsync(0)
      expect(fetch).toHaveBeenCalledOnce()
      expect(modal).not.toHaveBeenCalled()

      await vi.advanceTimersByTimeAsync(10_000)
      expect(guardSignal?.aborted).toBe(true)
      expect(modal).toHaveBeenCalledOnce()
      await modal.mock.lastCall![0].onCancel!()
      await switching
      expect(view.router.currentRoute.value.path).toBe(userPath)
      expect(panelMock.getPanel()).toBe(panel)

      slowRequest.resolve(Response.json({ code: 200 }))
      await vi.advanceTimersByTimeAsync(0)
      await expect(lateConfirmResult).resolves.toEqual({ confirmed: false })
      expect(modal).toHaveBeenCalledOnce()

      const normalConfirm = panel.confirm({ message: 'normal confirm' })
      await vi.advanceTimersByTimeAsync(0)
      expect(modal).toHaveBeenCalledTimes(2)
      await modal.mock.lastCall![0].onOk!()
      await expect(normalConfirm).resolves.toEqual({ confirmed: true })
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      view.app.unmount()
      vi.useRealTimers()
      error.mockRestore()
    }
  })

  it('独立子页通过 registerBeforeLeave 拦截返回，放行后回到主编辑页', async () => {
    const panelMock = mockPanelComponent()
    const subPage = { ...wheel, pageId: 'extra' }
    const script = detail('s', { info: { name: 'Script' } }, {})
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...script,
      editor: {
        ...script.editor,
        frontendSurfaces: { script: wheel },
        extraPages: { extra: subPage },
      },
    })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(panelMock.getPanel()?.mount.pageId).toBe(wheel.pageId))
      panelMock.getPanel()!.openPage('extra')
      await vi.waitFor(() =>
        expect(view.router.currentRoute.value.path).toBe(`${scriptPath}/page/extra`)
      )
      await vi.waitFor(() => expect(panelMock.getPanel()?.mount.pageId).toBe('extra'))
      const extraPanel = panelMock.getPanel()!
      let allow = false
      extraPanel.registerBeforeLeave!(() => allow)

      extraPanel.back()
      await nextTick()
      expect(view.router.currentRoute.value.path).toBe(`${scriptPath}/page/extra`)
      expect(panelMock.getPanel()).toBe(extraPanel)

      allow = true
      extraPanel.back()
      await vi.waitFor(() => expect(view.router.currentRoute.value.path).toBe(scriptPath))
      await vi.waitFor(() => expect(panelMock.getPanel()?.mount.pageId).toBe(wheel.pageId))
    } finally {
      view.app.unmount()
    }
  })

  it('切换运行方式后实时显示服务端分组，并自动保存', async () => {
    const state = detail(
      's',
      { Instance: { RunMode: 'cli' }, server: { Url: 'http://127.0.0.1:5073' } },
      {
        Instance: [{ field: 'RunMode', component: 'select' }],
        server: [{ field: 'Url', show_when: { 'Instance.RunMode': ['server'] } }],
      }
    )
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(state)
    const write = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValue({ code: 200 })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('select')).toBeDefined())
      expect(view.text()).not.toContain('Url')
      await fire(view.find('select')!, 'onUpdate:value', 'server')
      await vi.waitFor(() => expect(view.text()).toContain('Url'))
      await vi.waitFor(() =>
        expect(write).toHaveBeenCalledWith({
          scriptId: 's',
          data: { Instance: { RunMode: 'server' } },
        })
      )
    } finally {
      view.app.unmount()
    }
  })

  it.each(['same', 'unrelated', 'conflict', 'newer'])(
    '插件后台回读期间允许确认，仅拦截目标字段冲突：%s',
    async mode => {
      const panelMock = mockPanelComponent()
      const state = detail(
        'u',
        { info: { name: 'abc', notes: 'first' } },
        {
          info: [
            { field: 'name', editable: true },
            { field: 'notes', editable: true },
          ],
        }
      )
      const response = { ...state, editor: { ...state.editor, frontendSurfaces: { user: wheel } } }
      const read = deferred<Awaited<ReturnType<typeof Service.getUserApiScriptsUserGetPost>>>()
      const get = vi
        .spyOn(Service, 'getUserApiScriptsUserGetPost')
        .mockResolvedValueOnce(response)
        .mockImplementationOnce(() => read.promise)
        .mockResolvedValue(response)
      const confirm = vi.fn().mockResolvedValue(true)
      vi.spyOn(confirmation, 'useConfirm').mockReturnValue({ confirm, alert: vi.fn() })
      const write = vi
        .spyOn(axios, 'request')
        .mockResolvedValue({ status: 200, data: { code: 200 } })
      const view = await editorView(userPath, client)
      view.mount()
      try {
        await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
        const panel = panelMock.getPanel()!
        const change = { group: 'info', field: 'name', value: 'new' }
        const draftName = mode === 'newer' ? 'still editing' : change.value
        await panel.saveConfig([{ ...change, value: draftName }], 'draft')
        expect(panel.values.value.info!.name).toBe(draftName)
        const refreshing = client.invalidateQueries({ queryKey: ['declarative-config'] })
        await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(2))
        await nextTick()
        expect(panel.busy.value).toBe(false)
        await expect(panel.confirm({ message: 'switch server' })).resolves.toEqual({
          confirmed: true,
        })
        const saving = panel.saveConfig([change])
        await nextTick()
        const updated = structuredClone(response)
        if (mode === 'unrelated') updated.data.u!.info!.notes = 'changed elsewhere'
        const conflict = mode === 'conflict' || mode === 'newer'
        if (conflict) updated.data.u!.info!.name = 'changed elsewhere'
        read.resolve(updated)
        await refreshing
        if (conflict) {
          expect(await saving).toMatchObject({ ok: false, code: 'stale_config' })
          expect(panel.values.value.info!.name).toBe(
            mode === 'newer' ? draftName : 'changed elsewhere'
          )
          expect(write).not.toHaveBeenCalled()
        } else {
          expect(await saving).toMatchObject({ ok: true })
          expect(write).toHaveBeenCalledWith(
            expect.objectContaining({
              data: { scriptId: 's', userId: 'u', data: { info: { name: 'new' } } },
            })
          )
        }
      } finally {
        read.resolve(response)
        view.app.unmount()
      }
    }
  )

  it('后台回读时连续提交同一字段，前一笔的回读不会拒绝后一笔', async () => {
    const panelMock = mockPanelComponent()
    const state = (name: string) => {
      const data = detail('u', { info: { name } }, { info: [{ field: 'name', editable: true }] })
      return { ...data, editor: { ...data.editor, frontendSurfaces: { user: wheel } } }
    }
    const read = deferred<Awaited<ReturnType<typeof Service.getUserApiScriptsUserGetPost>>>()
    const get = vi
      .spyOn(Service, 'getUserApiScriptsUserGetPost')
      .mockResolvedValueOnce(state('old'))
      .mockImplementationOnce(() => read.promise)
      .mockResolvedValueOnce(state('first'))
      .mockResolvedValue(state('second'))
    const write = vi.spyOn(axios, 'request').mockResolvedValue({ status: 200, data: { code: 200 } })
    const view = await editorView(userPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
      const panel = panelMock.getPanel()!
      const refreshing = client.invalidateQueries({ queryKey: ['declarative-config'] })
      await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(2))
      await nextTick()
      const saves = ['first', 'second'].map(value =>
        panel.saveConfig([{ group: 'info', field: 'name', value }])
      )
      read.resolve(state('old'))
      await refreshing
      expect(await Promise.all(saves)).toMatchObject([{ ok: true }, { ok: true }])
      expect(write).toHaveBeenCalledTimes(2)
      expect(panel.values.value.info!.name).toBe('second')
    } finally {
      read.resolve(state('old'))
      view.app.unmount()
    }
  })

  it('失焦入队后继续键入，仅提交已结束编辑的值', async () => {
    const state = (name: string) =>
      detail(
        'u',
        { info: { name } },
        { info: [{ field: 'name', component: 'input', editable: true }] }
      )
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost')
      .mockResolvedValueOnce(state('initial'))
      .mockResolvedValueOnce(state('first'))
      .mockResolvedValue(state('second'))
    const first = deferred<ConfigUpdateOut>()
    const write = vi
      .spyOn(Service, 'updateUserApiScriptsUserUpdatePost')
      .mockImplementationOnce(() => first.promise)
      .mockResolvedValue({ code: 200 })
    const view = await editorView(userPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('input')).toBeDefined())
      const input = view.find('input')!
      await fire(input, 'onUpdate:value', 'first')
      await fire(input, 'onBlur')
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      await fire(input, 'onUpdate:value', 'second')
      await fire(input, 'onBlur')
      await fire(input, 'onUpdate:value', 'still typing')
      first.resolve({ code: 200 })
      await vi.waitFor(() => expect(write).toHaveBeenCalledTimes(2))
      expect(write.mock.lastCall![0].data).toEqual({ info: { name: 'second' } })
      expect(input.props.value).toBe('still typing')
    } finally {
      first.resolve({ code: 200 })
      view.app.unmount()
    }
  })

  it('账号字段在保存返回前改回原值，第二次修改仍会落盘', async () => {
    const state = (name: string) =>
      detail(
        'u',
        { info: { name } },
        { info: [{ field: 'name', component: 'input', editable: true }] }
      )
    const get = vi
      .spyOn(Service, 'getUserApiScriptsUserGetPost')
      .mockResolvedValueOnce(state('old'))
      .mockResolvedValueOnce(state('new'))
      .mockResolvedValueOnce(state('new'))
      .mockResolvedValue(state('old'))
    const first = deferred<ConfigUpdateOut>()
    const write = vi
      .spyOn(Service, 'updateUserApiScriptsUserUpdatePost')
      .mockImplementationOnce(() => first.promise)
      .mockResolvedValue({ code: 200 })
    const view = await editorView(userPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('input')).toBeDefined())
      const input = view.find('input')!
      await fire(input, 'onUpdate:value', 'new')
      await fire(input, 'onBlur')
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      expect(input.props.disabled).toBe(false)
      await fire(input, 'onUpdate:value', 'old')
      await fire(input, 'onBlur')
      await client.invalidateQueries({ queryKey: ['declarative-config'] })
      expect(input.props.value).toBe('old')
      first.resolve({ code: 200 })
      await vi.waitFor(() => expect(write).toHaveBeenCalledTimes(2))
      expect(write.mock.lastCall![0].data).toEqual({ info: { name: 'old' } })
      await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(4))
      expect(input.props.value).toBe('old')
    } finally {
      first.resolve({ code: 200 })
      view.app.unmount()
    }
  })

  it.each([
    ['user', true, true],
    ['user', false, false],
    ['script', true, undefined],
    ['script', false, false],
    ['setup', true, false],
    ['setup', false, undefined],
  ] as const)(
    '即时保存 %s 字段（区块模式 %s），回读时保留页面并在离开时归档',
    async (mode, blocks, autoSave) => {
      const id = mode === 'user' ? 'u' : 's'
      const state = detail(
        id,
        { info: { name: 'old' } },
        { info: [{ field: 'name', component: 'input', editable: true }] }
      )
      const response: Awaited<ReturnType<typeof Service.getUserApiScriptsUserGetPost>> = {
        ...state,
        editor: {
          ...state.editor,
          ...(autoSave !== undefined && { autoSave }),
          ...(blocks && { blocks: [{ kind: 'declarative', groups: ['info'] }] }),
          backupTargets: [
            { key: 'native', kind: BackupTargetHint.kind.SCRIPT, editorEvents: ['enter'] },
            { key: 'mas', kind: BackupTargetHint.kind.USER, editorEvents: ['leave'] },
          ],
        },
      }
      const readback = deferred<typeof response>()
      const get = vi
        .spyOn(
          Service,
          mode === 'user' ? 'getUserApiScriptsUserGetPost' : 'getScriptApiScriptsGetPost'
        )
        .mockResolvedValueOnce(response)
        .mockImplementation(() => readback.promise)
      const write = vi
        .spyOn(
          Service,
          mode === 'user'
            ? 'updateUserApiScriptsUserUpdatePost'
            : 'updateScriptApiScriptsUpdatePost'
        )
        .mockResolvedValue({ code: 200 })
      const archive = vi
        .spyOn(Service, 'ensureConfigBackupApiApiScriptsBackupEnsurePost')
        .mockResolvedValue({ code: 200, created: true, time: 't' })
      const view = await editorView(
        mode === 'user'
          ? userPath
          : mode === 'setup'
            ? '/scripts/s/setup/plugin/Demo15'
            : scriptPath,
        client
      )
      view.mount()
      try {
        await vi.waitFor(() => expect(view.find('input')).toBeDefined())
        const input = view.find('input')!
        const heading = view.find('h1')!
        await fire(input, 'onUpdate:value', 'new')
        expect(write).not.toHaveBeenCalled()
        await fire(input, 'onBlur')
        await vi.waitFor(() =>
          expect(write).toHaveBeenCalledWith({
            scriptId: 's',
            ...(mode === 'user' && { userId: 'u' }),
            data: { info: { name: 'new' } },
          })
        )
        await vi.waitFor(() => expect(get.mock.calls.length).toBeGreaterThan(1))
        expect(view.find('h1')).toBe(heading)
        expect(view.find('input')).toBe(input)
        expect(input.props.disabled).toBe(false)
        expect(view.all().some(node => node.props.spinning === true)).toBe(false)
        expect(view.text()).not.toContain('core.plugins.save')
        expect(view.text()).not.toContain('core.plugins.reload')
        state.data[id]!.info = { name: 'server-normalized' }
        readback.resolve(response)
        await vi.waitFor(() => expect(input.props.value).toBe('server-normalized'))
        expect(input.props.disabled).toBe(false)

        // 配置变更通知可以晚于保存回读，触发独立的后台刷新。
        const background = deferred<typeof response>()
        get.mockImplementationOnce(() => background.promise)
        const refreshing = client.invalidateQueries({ queryKey: ['declarative-config'] })
        await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(3))
        await nextTick()
        expect(input.props.disabled).toBe(false)
        background.resolve(response)
        await refreshing
        expect(message.success).not.toHaveBeenCalled()
        await view.router.push('/scripts')
        expect(archive.mock.calls.map(([req]) => [req.userId, req.target])).toEqual([
          [mode === 'user' ? 'u' : null, 'native'],
          [mode === 'user' ? 'u' : null, 'mas'],
        ])
      } finally {
        view.app.unmount()
      }
    }
  )

  it('跨区块更新联动选项，其中一个字段失效时禁用整页保存', async () => {
    const state = detail(
      's',
      { info: { Region: 'cn' }, run: { Profile: 'cn-profile' }, updates: { channel: 'stable' } },
      {
        info: [{ field: 'Region' }],
        run: [
          {
            field: 'Profile',
            component: 'select',
            option_source: 'profiles',
            depends_on: { region: 'info.Region' },
          },
        ],
        updates: [{ field: 'channel', component: 'select', option_source: 'channels' }],
      }
    )
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...state,
      editor: {
        ...state.editor,
        pluginName: 'demo15',
        blocks: [
          { kind: 'declarative', groups: ['info'] },
          { kind: 'declarative', groups: ['run'] },
          { kind: 'declarative', groups: ['updates'] },
        ],
      },
    })
    vi.spyOn(axios, 'request').mockImplementation(async config => {
      const url = new URL(config.url!, 'http://mas.test')
      const value = url.pathname.endsWith('/profiles')
        ? `${url.searchParams.get('region')}-profile`
        : 'stable'
      return { status: 200, data: { code: 200, data: [{ value }] } }
    })
    const view = await editorView(scriptPath, client)
    view.mount()
    const select = (value: string) =>
      view.all().find(node => node.tag === 'select' && node.props.value === value)!
    try {
      await vi.waitFor(() => {
        expect(select('cn-profile')?.props.options).toMatchObject([{ value: 'cn-profile' }])
        expect(select('stable')?.props.options).toMatchObject([{ value: 'stable' }])
      })
      await fire(view.find('input')!, 'onUpdate:value', 'jp')
      await vi.waitFor(() =>
        expect(select('cn-profile').props.options).toMatchObject([{ value: 'jp-profile' }])
      )
      expect(view.find('p', 'core.plugins.optionUnavailable')).toBeDefined()
      await fire(view.find('input')!, 'onBlur')
      expect(view.find('button', 'core.plugins.save')).toBeUndefined()
      await fire(select('cn-profile'), 'onUpdate:value', 'jp-profile')
      expect(view.find('p', 'core.plugins.optionUnavailable')).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  function mockBlockScript(mount: FrontendSurfaceMount | null) {
    const state = detail(
      's',
      { info: { name: 'before' }, run: { name: 'run', password: masked } },
      {
        info: [{ field: 'name', editable: true }],
        run: [
          { field: 'name', editable: true },
          { field: 'password', editable: true, secret: true, masked: true },
        ],
      }
    )
    return vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...state,
      editor: {
        ...state.editor,
        blocks: [
          { kind: 'declarative', groups: ['info'] },
          { kind: 'plugin', pageId: 'stage', fallbackGroups: ['run'], mount },
        ],
      },
    })
  }

  const stageMount = {
    ...wheel,
    pageId: 'stage',
    artifacts: { web: { entry: 'stage.js', panelApi: 2 } },
  }

  it('关窗等待插件保存并执行守卫，取消可销毁草稿确认，卸载后注销', async () => {
    const guard = vi.fn<() => boolean>().mockReturnValue(false)
    const panelMock = mockPanelComponent(panel => panel.registerBeforeLeave!(guard))
    mockBlockScript(stageMount)
    const writing = deferred<{ status: number; data: { code: number } }>()
    const pluginWrite = vi.spyOn(axios, 'request').mockReturnValueOnce(writing.promise)
    const explicitWrite = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValue({ code: 200 })
    const focus = vi.spyOn(window.electronAPI, 'windowFocus').mockResolvedValue()
    const destroy = vi.fn()
    const modal = vi.spyOn(Modal, 'confirm').mockReturnValue({ destroy, update: vi.fn() })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
      const panel = panelMock.getPanel()!
      const commit = panel.saveConfig([{ group: 'run', field: 'name', value: 'new' }], 'commit')
      await vi.waitFor(() => expect(pluginWrite).toHaveBeenCalledOnce())
      const closing = prepareAppClose()
      await nextTick()
      expect(guard).not.toHaveBeenCalled()
      writing.resolve({ status: 200, data: { code: 200 } })
      await expect(commit).resolves.toEqual({ ok: true })
      await expect(closing).resolves.toBe(false)
      expect(guard).toHaveBeenCalledOnce()
      expect(message.success).not.toHaveBeenCalled()
      expect(modal).not.toHaveBeenCalled()

      guard.mockReturnValue(true)
      await expect(prepareAppClose()).resolves.toBe(true)
      expect(focus).not.toHaveBeenCalled()
      await fire(view.find('input')!, 'onUpdate:value', 'draft')
      const confirming = prepareAppClose()
      await vi.waitFor(() => expect(modal).toHaveBeenCalledOnce())
      expect(focus).toHaveBeenCalledBefore(modal)
      await view.router.push('/scripts')
      expect(view.router.currentRoute.value.path).toBe(scriptPath)
      const repeatedClose = prepareAppClose()
      cancelAppClose()
      await expect(confirming).resolves.toBe(false)
      await expect(repeatedClose).resolves.toBe(false)
      expect(destroy).toHaveBeenCalledOnce()

      await fire(view.find('input')!, 'onBlur')
      await vi.waitFor(() => expect(explicitWrite).toHaveBeenCalledOnce())
      await vi.waitFor(() => expect(view.find('input')?.props.disabled).toBe(false))
      expect(message.success).not.toHaveBeenCalled()
      await fire(view.find('input')!, 'onUpdate:value', 'draft before unmount')
      expect(view.find('input')?.props.value).toBe('draft before unmount')
    } finally {
      cancelAppClose()
      view.app.unmount()
    }
    guard.mockClear()
    focus.mockRejectedValueOnce(new Error('编辑器卸载后不应拉起窗口'))
    await expect(prepareAppClose()).resolves.toBe(true)
    expect(guard).not.toHaveBeenCalled()
    expect(focus).toHaveBeenCalledOnce()
  })

  it('同面板 3 个挂起守卫与多插件区块共用 10 秒总预算，关窗可在预算内放行', async () => {
    const hanging1 = vi.fn(() => deferred<boolean>().promise)
    const hanging2 = vi.fn(() => deferred<boolean>().promise)
    const hanging3 = vi.fn(() => deferred<boolean>().promise)
    const secondBlockGuard = vi.fn(() => false)
    const mountedPages = new Set<string>()
    mockPanelComponent(panel => {
      mountedPages.add(panel.mount.pageId)
      if (panel.mount.pageId === 'stage') {
        panel.registerBeforeLeave!(hanging1)
        panel.registerBeforeLeave!(hanging2)
        panel.registerBeforeLeave!(hanging3)
      } else {
        panel.registerBeforeLeave!(secondBlockGuard)
      }
    })
    const state = detail(
      's',
      { info: { name: 'before' }, run: { name: 'run' }, Extra: { name: 'extra' } },
      {
        info: [{ field: 'name', editable: true }],
        run: [{ field: 'name', editable: true }],
        Extra: [{ field: 'name', editable: true }],
      }
    )
    const extraMount: FrontendSurfaceMount = {
      ...stageMount,
      pageId: 'extra-stage',
      artifacts: { web: { entry: 'extra-stage.js', panelApi: 2 } },
    }
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...state,
      editor: {
        ...state.editor,
        blocks: [
          { kind: 'declarative', groups: ['info'] },
          { kind: 'plugin', pageId: 'stage', fallbackGroups: ['run'], mount: stageMount },
          { kind: 'plugin', pageId: 'extra-stage', fallbackGroups: ['Extra'], mount: extraMount },
        ],
      },
    })
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(mountedPages).toEqual(new Set(['stage', 'extra-stage'])))
      vi.useFakeTimers()
      let settled = false
      const closing = prepareAppClose().then(result => {
        settled = true
        return result
      })
      await vi.advanceTimersByTimeAsync(0)
      expect(hanging1).toHaveBeenCalledOnce()
      expect(hanging2).not.toHaveBeenCalled()
      expect(hanging3).not.toHaveBeenCalled()
      expect(secondBlockGuard).not.toHaveBeenCalled()

      await vi.advanceTimersByTimeAsync(9_999)
      expect(settled).toBe(false)

      await vi.advanceTimersByTimeAsync(1)
      await expect(closing).resolves.toBe(true)
      expect(hanging2).not.toHaveBeenCalled()
      expect(hanging3).not.toHaveBeenCalled()
      expect(secondBlockGuard).not.toHaveBeenCalled()
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      cancelAppClose()
      view.app.unmount()
      vi.useRealTimers()
      error.mockRestore()
    }
  })

  it('宿主保存的校验错误只推给对应插件卡，卡片失效后在原处用草稿回退', async () => {
    const panelMock = mockPanelComponent()
    mockBlockScript(stageMount)
    vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost').mockResolvedValue({
      code: 422,
      fieldErrors: { 'info.name': 'Invalid script name', 'run.name': 'Invalid run name' },
    })
    const view = await editorView(scriptPath, client)
    view.mount()
    await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
    const panel = panelMock.getPanel()!
    try {
      await fire(view.find('input')!, 'onUpdate:value', 'draft script name')
      expect(
        await panel.saveConfig([{ group: 'run', field: 'name', value: 'draft run name' }], 'draft')
      ).toEqual({ ok: true })
      await fire(view.find('input')!, 'onBlur')
      await vi.waitFor(() =>
        expect(panel.fieldErrors.value).toEqual({ 'run.name': 'Invalid run name' })
      )
      await panelMock.crash()
      expect(view.find('article')).toBeUndefined()
      expect(view.find('aside')?.props.message).toBe('插件界面不可用，已切换到预设界面。')
      expect(view.text()).toMatch(/info[\s\S]*Invalid script name[\s\S]*run[\s\S]*Invalid run name/)
      expect(
        view
          .all()
          .filter(node => node.tag === 'input')
          .map(node => node.props.value)
      ).toEqual(expect.arrayContaining(['draft script name', 'draft run name']))
      expect(view.find('button', 'core.plugins.save')).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  it('没有声明式字段的托管仍挂载原生插件界面', async () => {
    const panelMock = mockPanelComponent()
    const state = detail('s', {}, {})
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...state,
      editor: { ...state.editor, frontendSurfaces: { script: wheel } },
    })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
      expect(hostRuntimeMock.load).toHaveBeenCalledWith(expect.stringMatching(/\/plan\.js$/))
      expect(view.find('input')).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  it.each(['missing web artifact', 'component render failure'])(
    'uses the declarative editor after %s',
    async reason => {
      const fallback = '插件界面不可用，已切换到预设界面。'
      const state = detail(
        'p',
        { First: { Count: 1 } },
        {
          First: [{ field: 'Count', editable: true, component: 'number' }],
        }
      )
      const mount: FrontendSurfaceMount = { ...wheel, artifacts: { ...wheel.artifacts } }
      let panelMock: ReturnType<typeof mockPanelComponent> | undefined
      if (reason === 'missing web artifact') {
        delete mount.artifacts.web
      } else {
        panelMock = mockPanelComponent()
      }
      vi.spyOn(Service, 'getPlanApiPlanGetPost').mockResolvedValue({
        ...state,
        editor: { ...state.editor, frontendSurfaces: { plan: mount } },
      })
      const view = await editorView('/plan', client)
      view.mount()
      try {
        if (reason === 'component render failure') {
          await vi.waitFor(() => expect(panelMock!.getPanel()).not.toBeNull())
          await panelMock!.crash()
        }
        await vi.waitFor(() => expect(view.find('input')).toBeDefined())
        expect(view.find('article')).toBeUndefined()
        expect(view.find('aside')?.props).toMatchObject({ type: 'info', message: fallback })
      } finally {
        view.app.unmount()
      }
    }
  )

  it('Demo15 计划用当前激活标识保存单字段，保留失败草稿并阻止锁定写入', async () => {
    const panelMock = mockPanelComponent()
    const state = detail(
      'p',
      { First: { Count: 1 }, Second: { Count: 2, password: 'old' }, Third: { Count: 3 } },
      {
        First: [{ field: 'Count', editable: true }],
        Second: [
          { field: 'Count', editable: true },
          { field: 'password', secret: true, editable: true },
          { field: 'run', component: 'button', state: TriggerUiState.IDLE, editable: true },
        ],
        Third: [{ field: 'Count', editable: true }],
      }
    )
    const config = {
      ...state,
      editor: { ...state.editor, locked: false, frontendSurfaces: { plan: wheel } },
    }
    const read = vi
      .spyOn(Service, 'getPlanApiPlanGetPost')
      .mockResolvedValue(structuredClone(config))
    const writes: unknown[] = []
    const headers = {
      'X-Plugin-Ui-Provider': 'demo15',
      'X-Plugin-Ui-Activation': 'activation',
      'X-Plugin-Ui-Page': 'plan',
    }
    let fail = false
    const network = vi.spyOn(axios, 'request').mockImplementation(async request => {
      expect(request.headers).toMatchObject(headers)
      const path = new URL(request.url!, 'http://mas.test').pathname
      writes.push({ path, body: request.data })
      if (path === '/api/config/triggers/write')
        return { status: 200, data: { code: 200, data: 'job' } }
      if (fail)
        return {
          status: 200,
          data: { code: 422, message: 'Invalid count', fieldErrors: { 'Second.Count': 'invalid' } },
        }
      const body = request.data as { data: SettingsValues }
      Object.assign(config.data.p.Second, body.data.Second)
      read.mockResolvedValue(structuredClone(config))
      return { status: 200, data: { code: 200 } }
    })
    const actionState = vi
      .spyOn(Service, 'getConfigTriggerResultApiConfigTriggersResultPost')
      .mockResolvedValue({ code: 200, data: { state: BackgroundTaskState.SUCCEEDED } })
    const view = await editorView('/plan', client)
    view.mount()
    await vi.waitFor(() => expect(panelMock.getPanel()).not.toBeNull())
    const panel = panelMock.getPanel()!
    const reloaded = vi.fn()
    panel.onConfigReloaded(reloaded)
    const change = (group: string, value: number) => ({ group, field: 'Count', value })
    try {
      expect(hostRuntimeMock.load).toHaveBeenCalledWith(
        expect.stringMatching(/\/api\/plugin\/demo15\/ui\/r1\/plan\.js$/)
      )
      expect(await panel.saveConfig([change('First', 4)], 'draft')).toEqual({ ok: true })
      expect(network).not.toHaveBeenCalled()
      expect(
        await panel.saveConfig(
          [change('Second', 5), { group: 'Second', field: 'password', value: 'replacement' }],
          'commit'
        )
      ).toEqual({ ok: true })
      expect(writes).toEqual([
        {
          path: '/api/plan/update',
          body: { planId: 'p', data: { Second: { Count: 5, password: 'replacement' } } },
        },
      ])
      expect(reloaded).toHaveBeenCalled()
      expect(panel.values.value).toMatchObject({
        First: { Count: 4 },
        Second: { Count: 5 },
        Third: { Count: 3 },
      })
      fail = true
      expect(await panel.saveConfig([change('Second', 6)], 'commit')).toEqual({
        ok: false,
        code: '422',
        message: 'Invalid count',
        fieldErrors: { 'Second.Count': 'invalid' },
      })
      expect(panel.values.value).toMatchObject({ First: { Count: 4 }, Second: { Count: 6 } })
      expect(await panel.runAction('Second', 'run', true)).toBe('success')
      actionState.mockResolvedValue({ code: 200, data: { state: BackgroundTaskState.CANCELLED } })
      expect(await panel.runAction('Second', 'run', true)).toBe('cancelled')
      expect(writes.slice(2)).toEqual(
        Array.from({ length: 2 }, () => ({
          path: '/api/config/triggers/write',
          body: { configUid: 'p', group: 'Second', field: 'run', value: true },
        }))
      )
      config.editor.locked = true
      config.data.p.Third.Count = 8
      read.mockResolvedValue(structuredClone(config))
      await client.refetchQueries({ queryKey: ['declarative-config'] })
      await vi.waitFor(() => {
        expect(panel.values.value).toMatchObject({
          First: { Count: 4 },
          Second: { Count: 6 },
          Third: { Count: 8 },
        })
        expect(panel.locked.value).toBe(true)
        expect(panel.busy.value).toBe(false)
      })
      network.mockClear()
      expect(await panel.saveConfig([change('Second', 7)], 'commit')).toMatchObject({
        ok: false,
        code: 'read_only',
      })
      expect(network).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
    }
  })
  it('自动保存等待联动选项修正后，一并提交已结束编辑的依赖字段', async () => {
    const state = detail(
      's',
      { Setup: { Region: 'cn', Profile: 'cn-profile' } },
      {
        Setup: [
          { field: 'Region' },
          {
            field: 'Profile',
            component: 'select',
            option_source: 'profiles',
            depends_on: { region: 'Setup.Region' },
          },
        ],
      }
    )
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...state,
      editor: { ...state.editor, pluginName: 'demo15' },
    })
    vi.spyOn(axios, 'request').mockImplementation(async config => {
      const url = new URL(config.url!, 'http://mas.test')
      expect(url.pathname).toBe('/api/plugin/demo15/options/profiles')
      const value = url.searchParams.get('region') + '-profile'
      return { status: 200, data: { code: 200, data: [{ value }] } }
    })
    const write = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValue({ code: 200 })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() =>
        expect(view.find('select')?.props.options).toMatchObject([{ value: 'cn-profile' }])
      )
      await fire(view.find('input')!, 'onUpdate:value', 'jp')
      await vi.waitFor(() => expect(view.find('p', 'core.plugins.optionUnavailable')).toBeDefined())
      await fire(view.find('input')!, 'onBlur')
      expect(write).not.toHaveBeenCalled()
      expect(view.find('select')!.props.value).toBe('cn-profile')
      await fire(view.find('select')!, 'onUpdate:value', 'jp-profile')
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      await vi.waitFor(() => expect(view.find('input')!.props.disabled).toBe(false))
      expect(write.mock.calls).toEqual([
        [{ scriptId: 's', data: { Setup: { Region: 'jp', Profile: 'jp-profile' } } }],
      ])
    } finally {
      view.app.unmount()
    }
  })
  it('字段保存和回读期间仅禁用动作，回读后点击只执行一次', async () => {
    const state = (name: string) =>
      detail(
        's',
        { info: { path: 'old', name } },
        {
          info: [
            { field: 'path', component: 'path', action_ref: 'info.Discover' },
            { field: 'name', component: 'input', editable: true },
            { field: 'Discover', component: 'button', editable: true },
            { field: 'Check', component: 'button', editable: true },
          ],
        }
      )
    const read = deferred<Awaited<ReturnType<typeof Service.getScriptApiScriptsGetPost>>>()
    const get = vi
      .spyOn(Service, 'getScriptApiScriptsGetPost')
      .mockResolvedValueOnce(state('one'))
      .mockImplementationOnce(() => read.promise)
      .mockResolvedValue(state('two'))
    vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost').mockResolvedValue({ code: 200 })
    const command = vi
      .spyOn(Service, 'writeConfigTriggerApiConfigTriggersWritePost')
      .mockResolvedValue({ code: 200, data: 'job' })
    vi.spyOn(Service, 'getConfigTriggerResultApiConfigTriggersResultPost').mockResolvedValue({
      code: 200,
      data: { state: BackgroundTaskState.SUCCEEDED },
    })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('button', 'Discover')).toBeDefined())
      const name = view.all().find(node => node.tag === 'input' && node.props.value === 'one')!
      await fire(name, 'onUpdate:value', 'two')
      await fire(name, 'onBlur')
      await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(2))
      expect(name.props.disabled).toBeFalsy()
      for (const label of ['Discover', 'Check'])
        expect(view.find('button', label)!.props.disabled).toBe(true)
      read.resolve(state('two'))
      await vi.waitFor(() => expect(view.find('button', 'Discover')!.props.disabled).toBeFalsy())
      await view.click('Discover')
      await vi.waitFor(() => expect(command).toHaveBeenCalledOnce())
    } finally {
      read.resolve(state('two'))
      view.app.unmount()
    }
  })

  it('行内动作使用本配置的可见触发器，放弃路径草稿后回读并保留其他修改', async () => {
    const hints = {
      info: [
        { field: 'path', component: 'path', editable: true, action_ref: 'info.Discover' },
        { field: 'name', editable: true },
        { field: 'Discover', component: 'button', editable: true },
      ],
    }
    const read = vi
      .spyOn(Service, 'getScriptApiScriptsGetPost')
      .mockResolvedValue(detail('s', { info: { path: 'old', name: 'one' } }, hints))
    const write = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue({ code: 200 })
    const command = vi
      .spyOn(Service, 'writeConfigTriggerApiConfigTriggersWritePost')
      .mockResolvedValue({ code: 200, data: 'job' })
    vi.spyOn(Service, 'getConfigTriggerResultApiConfigTriggersResultPost').mockResolvedValue({
      code: 200,
      data: { state: BackgroundTaskState.SUCCEEDED },
    })
    const confirm = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    vi.spyOn(confirmation, 'useConfirm').mockReturnValue({ confirm, alert: vi.fn() })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('button', 'Discover')).toBeDefined())
      const owner = view
        .all()
        .find(node => node.tag === 'div' && node.props['aria-label'] === 'path')!
      const triggers = view
        .all()
        .filter(node => node.tag === 'button' && view.text(node) === 'Discover')
      expect(triggers).toHaveLength(1)
      expect(view.all(owner)).toContain(triggers[0])
      const input = (value: string) =>
        view.all().find(node => node.tag === 'input' && node.props.value === value)!
      await fire(input('old'), 'onUpdate:value', 'draft')
      await fire(input('draft'), 'onBlur')
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      await vi.waitFor(() => expect(view.find('button', 'Discover')!.props.disabled).toBeFalsy())
      await fire(input('one'), 'onUpdate:value', 'unsaved')
      await view.click('Discover')
      await vi.waitFor(() => expect(confirm).toHaveBeenCalledOnce())
      expect(command).not.toHaveBeenCalled()
      expect(input('draft')).toBeDefined()
      read.mockResolvedValue(detail('s', { info: { path: 'discovered', name: 'one' } }, hints))
      await view.click('Discover')
      await vi.waitFor(() => expect(input('discovered')).toBeDefined())
      expect(command).toHaveBeenCalledWith({
        configUid: 's',
        group: 'info',
        field: 'Discover',
        value: true,
      })
      expect(input('unsaved')).toBeDefined()
      await fire(input('unsaved'), 'onBlur')
      await vi.waitFor(() => expect(write).toHaveBeenCalledTimes(2))
      expect(write.mock.lastCall![0].data).toEqual({ info: { name: 'unsaved' } })
      client.setQueryData(['config-triggers', 'active'], {
        code: 200,
        data: [{ configUid: 's', group: 'info', field: 'Discover' }],
      })
      await vi.waitFor(() => expect(view.find('button', 'Discover')!.props.disabled).toBe(true))
    } finally {
      view.app.unmount()
    }
  })
  it('专项导入直接走通用触发器并显示专项返回的失败原因', async () => {
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(
      detail('s', {}, { action: [{ field: 'import_native', component: 'button', editable: true }] })
    )
    const command = vi
      .spyOn(Service, 'writeConfigTriggerApiConfigTriggersWritePost')
      .mockResolvedValue({ code: 200, data: 'job' })
    vi.spyOn(Service, 'getConfigTriggerResultApiConfigTriggersResultPost').mockResolvedValue({
      code: 200,
      data: { state: BackgroundTaskState.FAILED, message: '托管或账号正在使用' },
    })
    const confirm = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    vi.spyOn(confirmation, 'useConfirm').mockReturnValue({ confirm, alert: vi.fn() })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('button', 'import_native')).toBeDefined())
      await view.click('import_native')
      expect(confirm).not.toHaveBeenCalled()
      await vi.waitFor(() => expect(message.error).toHaveBeenCalledWith('托管或账号正在使用'))
      expect(command).toHaveBeenCalledExactlyOnceWith({
        configUid: 's',
        group: 'action',
        field: 'import_native',
        value: true,
      })
      expect(message.success).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
    }
  })
  it('托管进入和保存后归档，强制恢复成功才回读并替换草稿', async () => {
    const state = detail(
      's',
      { run: { Retries: 1 } },
      { run: [{ field: 'Retries', component: 'number' }] }
    )
    const pool = { key: 'run', kind: BackupTargetHint.kind.SCRIPT }
    const get = vi
      .spyOn(Service, 'getScriptApiScriptsGetPost')
      .mockResolvedValue({ ...state, editor: { ...state.editor, backupTargets: [pool] } })
    const ensure = vi
      .spyOn(Service, 'ensureConfigBackupApiApiScriptsBackupEnsurePost')
      .mockResolvedValue({ code: 200, created: true, time: 't' })
    const time = '20261125_101112'
    const list = vi
      .spyOn(Service, 'listConfigBackupsApiApiScriptsBackupListGet')
      .mockResolvedValue({ code: 200, data: [{ time }] })
    const restore = vi
      .spyOn(Service, 'restoreConfigBackupApiApiScriptsBackupRestorePost')
      .mockResolvedValueOnce({ code: 409, target: 'run' })
      .mockResolvedValue({ code: 200, target: 'run' })
    vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost').mockResolvedValue({ code: 200 })
    const confirm = vi.fn<(options: ConfirmOptions) => Promise<boolean>>()
    vi.spyOn(confirmation, 'useConfirm').mockReturnValue({ confirm, alert: vi.fn() })
    const view = await editorView(scriptPath, client)
    view.stub({ AListItem: 'div', ASegmented: 'div', NoData: 'div' })
    view.app.component(
      'AModal',
      defineComponent({
        props: ['open'],
        setup:
          (props, { slots }) =>
          () =>
            props.open && h('dialog', slots.default?.()),
      })
    )
    view.app.component(
      'AList',
      defineComponent({
        props: ['dataSource'],
        setup:
          (props, { slots }) =>
          () =>
            h(
              'div',
              props.dataSource.map((item: unknown) => slots.renderItem?.({ item }))
            ),
      })
    )
    view.mount()
    try {
      await vi.waitFor(() =>
        expect(ensure).toHaveBeenCalledWith({ scriptId: 's', userId: null, target: 'run' })
      )
      await fire(view.find('input')!, 'onUpdate:value', 2)
      await fire(view.find('input')!, 'onBlur')
      await vi.waitFor(() => {
        expect(ensure).toHaveBeenCalledTimes(2)
        expect(view.find('input')!.props.disabled).toBe(false)
      })
      await fire(view.find('input')!, 'onUpdate:value', 9)
      expect(view.find('button', 'core.edit.configRestoreTitle')).toBeUndefined()
      await vi.waitFor(() =>
        expect(view.find('button', 'core.edit.configRestoreAction')).toBeDefined()
      )
      expect(list).toHaveBeenCalledWith('s', 'run', null)
      await view.click('core.edit.configRestoreAction')
      expect(restore).not.toHaveBeenCalled()
      await confirm.mock.lastCall![0].onOk!()
      expect(view.find('input')!.props.value).toBe(9)
      const updated = detail('s', { run: { Retries: 6 } }, state.data.s!.ui.hints)
      get.mockResolvedValue({ ...updated, editor: { ...updated.editor, backupTargets: [pool] } })
      await confirm.mock.lastCall![0].onOk!()
      expect(restore).toHaveBeenLastCalledWith({
        scriptId: 's',
        userId: null,
        target: 'run',
        time,
        force: true,
      })
      await vi.waitFor(() => expect(view.find('input')!.props.value).toBe(6))
      expect(view.find('button', 'core.plugins.save')).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  it.each([false, true])('只有归档池的配置仍有恢复入口（区块模式：%s）', async blockMode => {
    const state = detail('s', {}, {})
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...state,
      editor: {
        ...state.editor,
        backupTargets: [{ key: 'archive', kind: BackupTargetHint.kind.SCRIPT }],
        blocks: blockMode ? [{ kind: 'host', name: HostBlockName.CONFIG_RESTORE }] : undefined,
      },
    })
    vi.spyOn(Service, 'ensureConfigBackupApiApiScriptsBackupEnsurePost').mockResolvedValue({
      code: 200,
      created: false,
      time: '',
    })
    const { html } = await render(scriptPath)
    const buttons = html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g) ?? []
    expect(buttons.filter(button => button.includes('core.edit.configRestoreTitle'))).toHaveLength(
      0
    )
    expect(html.match(/class="[^"]*config-restore-group[^"]*"/g)).toHaveLength(1)
    expect(html).not.toContain('core.plugins.noConfigFields')
  })

  it.each([
    ['script', 's', 'default', 'core.edit.openConfigWindow', 'core.scheduler.mode.scriptView'],
    ['user', 'u', 'u', 'core.edit.accountScriptConfig', 'core.edit.accountScriptView'],
  ] as const)(
    '%s 在返回前合并两种操作，菜单按配置来源打开预览',
    async (mode, id, owner, editLabel, viewLabel) => {
      const response = nativeDetail(id, 'config', 'native')
      response.data[id]!.info.supported_modes = [TaskMode.SCRIPT_VIEW, TaskMode.SCRIPT_CONFIG]
      if (mode === 'script')
        vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(response)
      else vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue(response)
      const start = mockNativeTask('session')
      const view = await editorView(mode === 'script' ? scriptPath : userPath, client)
      view.mount()
      try {
        await vi.waitFor(() => expect(view.find('split-button')).toBeDefined())
        const split = view.find('split-button')!
        expect(split.parent).toBe(view.find('button', 'core.comp.back')?.parent)
        expect(view.find('button', editLabel)?.parent).toBe(split)
        expect(view.all().indexOf(split)).toBeLessThan(
          view.all().indexOf(view.find('button', 'core.comp.back')!)
        )
        expect(view.find('menu', viewLabel)).toBeDefined()
        if (mode === 'script') expect(view.text()).not.toContain('core.edit.configurationSource')
        await view.click(viewLabel)
        await vi.waitFor(() =>
          expect(start).toHaveBeenCalledWith({
            mode: TaskMode.SCRIPT_VIEW,
            tasks: { 0: { uid: 's', children: { 0: { uid: owner } } } },
          })
        )
      } finally {
        view.app.unmount()
      }
    }
  )

  it.each([
    ['script', 'view', 'shared', 'default'],
    ['script', 'config', 'shared', 'default'],
    ['user', 'config', 'shared', 'default'],
    ['user', 'view', 'shared', 'default'],
    ['user', 'view', 'independent', 'u'],
    ['user', 'config', 'independent', 'u'],
    ['user', 'view', 'native', 'u'],
    ['user', 'config', 'native', 'u'],
  ] as const)(
    '%s %s 按 %s 来源下发目标并按模式关闭或保存',
    async (mode, session, source, owner) => {
      const id = mode === 'script' ? 's' : 'u'
      const nativeMode = session === 'view' ? TaskMode.SCRIPT_VIEW : TaskMode.SCRIPT_CONFIG
      const response = nativeDetail(id, session, source)
      const read =
        mode === 'script'
          ? vi.spyOn(Service, 'getScriptApiScriptsGetPost')
          : vi.spyOn(Service, 'getUserApiScriptsUserGetPost')
      read.mockResolvedValue(response)
      const start = mockNativeTask('session')
      const stop = vi.spyOn(taskApi, 'stopNativeConfig').mockResolvedValue({ code: 200 })
      const view = await editorView(mode === 'script' ? scriptPath : userPath, client)
      view.mount()
      try {
        const configLabel =
          mode === 'user' ? 'core.edit.accountScriptConfig' : 'core.edit.openConfigWindow'
        const viewLabel =
          mode === 'user' ? 'core.edit.accountScriptView' : 'core.scheduler.mode.scriptView'
        const launch = session === 'view' ? viewLabel : configLabel
        await vi.waitFor(() => expect(view.find('button', launch)).toBeDefined())
        expect(view.find('button', session === 'view' ? configLabel : viewLabel)).toBeUndefined()
        await view.click(launch)
        await vi.waitFor(() =>
          expect(start).toHaveBeenCalledWith({
            mode: nativeMode,
            tasks: { 0: { uid: 's', children: { 0: { uid: owner } } } },
          })
        )
        client.setQueryData(
          [
            'script-config-lock',
            mode === 'script' ? { scriptId: 's' } : { scriptId: 's', userId: 'u' },
          ],
          { code: 200, locked: true }
        )
        const stopLabel =
          session === 'view' ? 'core.edit.generalViewClose' : 'core.scripts.mask.saveConfig'
        await vi.waitFor(() => expect(view.find('button', stopLabel)).toBeDefined(), {
          timeout: 4000,
        })
        await vi.waitFor(() =>
          expect(view.all().some(node => node.props.inert === true)).toBe(true)
        )
        expect(start).toHaveBeenCalledTimes(1)
        const locked = view.all().find(node => node.props.inert === true)!
        const dialog = view.all().find(node => node.props.role === 'dialog')!
        expect(dialog).toBeDefined()
        expect(dialog.props.closable).toBe(false)
        expect(dialog.props.keyboard).toBe(false)
        expect(dialog.props.maskClosable).toBe(false)
        const stopButtons = view
          .all()
          .filter(node => node.tag === 'button' && view.text(node).trim() === stopLabel)
        expect(stopButtons).toHaveLength(1)
        const button = stopButtons[0]!
        expect(view.all(dialog)).toContain(button)
        expect(view.all(locked)).not.toContain(button)
        expect(button.props.disabled).toBeFalsy()
        read.mockResolvedValue(
          detail(id, { run: { name: 'after native' } }, { run: [{ field: 'name' }] })
        )
        await view.click(stopLabel)
        await vi.waitFor(() =>
          expect(stop).toHaveBeenCalledWith('session', session === 'view' ? 'close' : 'save')
        )
        await vi.waitFor(() => expect(view.find('input')?.props.value).toBe('after native'))
        expect(view.find('button', stopLabel)).toBeUndefined()
        expect(view.all().find(node => node.props.role === 'dialog')).toBeUndefined()
      } finally {
        view.app.unmount()
      }
    }
  )

  it('查看会话关闭失败时在弹窗内提示错误并保留弹窗，停止中防重入且重试成功后关闭', async () => {
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(nativeDetail('s', 'view'))
    mockNativeTask('view-session')
    let resolveFirstStop!: (value: { code: number; message: string }) => void
    const firstStop = new Promise<{ code: number; message: string }>(resolve => {
      resolveFirstStop = resolve
    })
    const stop = vi
      .spyOn(taskApi, 'stopNativeConfig')
      .mockReturnValueOnce(firstStop)
      .mockResolvedValueOnce({ code: 200 })
    const view = await editorView(scriptPath, client)
    view.mount()
    try {
      await vi.waitFor(() =>
        expect(view.find('button', 'core.scheduler.mode.scriptView')).toBeDefined()
      )
      await view.click('core.scheduler.mode.scriptView')
      await vi.waitFor(() =>
        expect(view.find('button', 'core.edit.generalViewClose')).toBeDefined()
      )

      // 连续点击在停止请求未返回前只发一次请求
      await view.click('core.edit.generalViewClose')
      await view.click('core.edit.generalViewClose')
      expect(stop).toHaveBeenCalledTimes(1)

      resolveFirstStop({ code: 500, message: 'busy' })
      await vi.waitFor(() =>
        expect(message.error).toHaveBeenCalledWith('core.plan.universal.stopFailed')
      )
      const dialog = view.all().find(node => node.props.role === 'dialog')!
      expect(dialog).toBeDefined()
      expect(view.all(dialog).find(node => node.tag === 'aside')?.props.message).toBe(
        'core.plan.universal.stopFailed'
      )

      await view.click('core.edit.generalViewClose')
      await vi.waitFor(() => expect(stop).toHaveBeenCalledTimes(2))
      await vi.waitFor(() =>
        expect(view.all().find(node => node.props.role === 'dialog')).toBeUndefined()
      )
    } finally {
      view.app.unmount()
    }
  })

  it('插件子页可打开配置恢复弹窗并承接原生会话弹窗', async () => {
    vi.spyOn(message, 'warning').mockImplementation(vi.fn())
    const state = nativeDetail('s', 'config')
    const subPageMount: FrontendSurfaceMount = {
      ...wheel,
      pageId: 'slot-manage',
      artifacts: { web: { entry: 'slot-manage.js', panelApi: 2 } },
    }
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      ...state,
      editor: {
        ...state.editor,
        backupTargets: [{ key: 'archive', kind: BackupTargetHint.kind.SCRIPT }],
        extraPages: { 'slot-manage': subPageMount },
      },
    })
    vi.spyOn(axios, 'post').mockResolvedValue({ data: { code: 200, data: [] } })
    mockNativeTask('subpage-session')
    const stop = vi.spyOn(taskApi, 'stopNativeConfig').mockResolvedValue({ code: 200 })
    let capturedPanel: PluginPanelContext | undefined
    hostRuntimeMock.load.mockResolvedValue(
      defineComponent({
        props: { panel: { type: Object, required: true } },
        setup(props) {
          capturedPanel = props.panel as PluginPanelContext
          return () => h('div', 'subpage-ready')
        },
      })
    )
    const view = await editorView('/scripts/s/edit/plugin/Demo15/page/slot-manage', client)
    view.mount()
    try {
      await vi.waitFor(() => expect(capturedPanel).toBeDefined())
      capturedPanel!.openRestoreModal()
      await nextTick()
      const restoreDialog = view
        .all()
        .find(
          node =>
            node.props.role === 'dialog' && view.text(node).includes('core.edit.configRestoreTitle')
        )
      expect(restoreDialog).toBeDefined()

      await capturedPanel!.startNativeSession()
      await vi.waitFor(() =>
        expect(view.find('button', 'core.scripts.mask.saveConfig')).toBeDefined()
      )
      await view.click('core.scripts.mask.saveConfig')
      await vi.waitFor(() => expect(stop).toHaveBeenCalledWith('subpage-session', 'save'))
      await vi.waitFor(() =>
        expect(message.success).toHaveBeenCalledWith('core.plan.universal.sessionSaved')
      )
    } finally {
      view.app.unmount()
    }
  })
  it('启动响应迟到时允许离开，只关闭该响应返回的任务', async () => {
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue(nativeDetail('u', 'config'))
    let accept!: (value: TaskCreateOut) => void
    const start = vi.spyOn(Service, 'addTaskApiDispatchStartPost').mockReturnValue(
      new CancelablePromise<TaskCreateOut>(resolve => {
        accept = resolve
      })
    )
    const cancelStop = vi.fn()
    const stop = vi
      .spyOn(Service, 'stopTaskApiDispatchStopPost')
      .mockReturnValueOnce(
        new CancelablePromise<OutBase>((_, __, onCancel) => {
          onCancel(cancelStop)
        })
      )
      .mockResolvedValue({ code: 200 })
    const view = await editorView(userPath, client)
    view.mount()
    try {
      const launch = 'core.edit.accountScriptConfig'
      await vi.waitFor(() => expect(view.find('button', launch)).toBeDefined())
      vi.useFakeTimers()
      const opening = view.click(launch)
      await vi.advanceTimersByTimeAsync(1500)
      const navigation = view.router.push('/scripts')
      await vi.advanceTimersByTimeAsync(8500)
      await navigation
      await opening
      expect(view.router.currentRoute.value.path).toBe('/scripts')
      expect(stop).not.toHaveBeenCalled()
      accept({ code: 200, taskId: 'session' })
      await vi.advanceTimersByTimeAsync(10000)
      expect(start).toHaveBeenCalledExactlyOnceWith({
        mode: TaskMode.SCRIPT_CONFIG,
        tasks: { 0: { uid: 's', children: { 0: { uid: 'u' } } } },
      })
      expect(cancelStop).toHaveBeenCalledTimes(1)
      expect(stop.mock.calls).toEqual([
        [{ taskId: 'session', nativeConfigAction: 'close' }],
        [{ taskId: 'session', nativeConfigAction: 'close' }],
      ])
      expect(message.success).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
      vi.useRealTimers()
    }
  })

  it('读取托管声明和翻译，保存修改时省略掩码令牌', async () => {
    const get = vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(
      detail(
        's',
        { run: { Retries: 1, Token: masked } },
        {
          run: [
            { field: 'Retries', component: 'number' },
            { field: 'Token', secret: true, masked: true },
          ],
        }
      )
    )
    const update = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValue({ code: 200 })
    const { html, edit, save } = await render(scriptPath)
    expect(get).toHaveBeenCalledWith({ scriptId: 's' })
    expect(html).toContain('Retry count')
    expect(html).not.toContain(masked)
    edit.get(1)!(3)
    await save()
    expect(update).toHaveBeenCalledWith({ scriptId: 's', data: { run: { Retries: 3 } } })
  })

  it('编辑所选账号时只写入修改的凭据', async () => {
    const get = vi
      .spyOn(Service, 'getUserApiScriptsUserGetPost')
      .mockResolvedValue(
        detail(
          'u',
          { info: { id: 'alice', password: masked } },
          { info: [{ field: 'id' }, { field: 'password', masked: true, secret: true }] }
        )
      )
    const update = vi
      .spyOn(Service, 'updateUserApiScriptsUserUpdatePost')
      .mockResolvedValue({ code: 200 })
    const { html, edit, save } = await render(userPath)
    expect(get).toHaveBeenCalledWith({ scriptId: 's', userId: 'u' })
    expect(html).toContain('value="alice"')
    edit.get('alice')!('bob')
    await save()
    expect(update).toHaveBeenCalledWith({
      scriptId: 's',
      userId: 'u',
      data: { info: { id: 'bob' } },
    })
  })

  it('转置计划的列对应配置组，修改第二列只更新 Second.Count', async () => {
    const count = { field: 'Count', component: 'number' }
    const get = vi
      .spyOn(Service, 'getPlanApiPlanGetPost')
      .mockResolvedValue(
        detail(
          'p',
          { First: { Count: 2 }, Second: { Count: 5 } },
          { First: [count], Second: [count] },
          planTables
        )
      )
    const update = vi.spyOn(Service, 'updatePlanApiPlanUpdatePost').mockResolvedValue({ code: 200 })
    const { html, edit, save } = await render('/plan')
    expect(get).toHaveBeenCalledWith({ planId: 'p' })
    expect(html).toContain('Tasks')
    expect(html.match(/<thead\b[\s\S]*?<\/thead>/)?.[0]).toMatch(/First[\s\S]*Second/)
    edit.get(5)!(7)
    await save()
    expect(update).toHaveBeenCalledWith({ planId: 'p', data: { Second: { Count: 7 } } })
  })

  it('整批校验失败时保留两个编辑值，把错误放在被拒字段内', async () => {
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(
      detail(
        's',
        { run: { Retries: 1, mode: 'once' } },
        { run: [{ field: 'Retries', component: 'number' }, { field: 'mode' }] }
      )
    )
    const update = vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost').mockResolvedValue({
      code: 422,
      message: 'Invalid settings',
      fieldErrors: { 'run.Retries': 'Must be nonnegative' },
    })
    const { html } = await render(scriptPath, async editor => {
      editor.draft.update('run', 'Retries', -1)
      editor.draft.update('run', 'mode', 'repeat')
      expect(await editor.save()).toBe(false)
    })
    expect(update).toHaveBeenCalledWith({
      scriptId: 's',
      data: { run: { Retries: -1, mode: 'repeat' } },
    })
    const field = html.slice(
      html.indexOf('aria-label="Retry count"'),
      html.indexOf('aria-label="mode"')
    )
    expect(field).toContain('value="-1"')
    expect(field).toMatch(/role="alert"[^>]*>Must be nonnegative</)
    expect(html).toContain('value="repeat"')
  })

  it('锁定的账号字段保留原值并禁用输入', async () => {
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue(
      detail('u', { info: { id: 'alice' } }, { info: [{ field: 'id', editable: false }] })
    )
    const { html } = await render(userPath)
    expect(html).toMatch(/<input\b(?=[^>]*\bdisabled\b)(?=[^>]*value="alice")[^>]*>/)
  })
})
