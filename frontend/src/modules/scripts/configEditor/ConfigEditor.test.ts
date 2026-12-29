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
  type ConfigBackupRestoreOut,
  type ConfigEntry_ui,
  type ConfigUpdateOut,
  type FrontendSurfaceMount,
  type OutBase,
  type PlanGetOut,
  type TaskCreateOut,
} from '@/api'
import { editorView } from '../../../../tests/declarativeEditorView'
import { queryClient } from '@/core/services/queryClient'
import { deferred, fire } from '../../../../tests/vueRenderer'
import type { PluginPanelContext } from '@/plugin-panel/runtime/usePluginUiRuntime'
import { usePanel } from '@/plugin-panel/runtime/panelRuntime'
import type { ConfirmOptions } from '@/shared/composables/useConfirm'
import * as confirmation from '@/shared/composables/useConfirm'
import { cancelAppClose, prepareAppClose } from '@/core/lifecycle/appCloseGuards'
import * as taskApi from '@/core/tasks/useTaskApi'
import { disposeTaskRuntimeState } from '@/core/tasks/useTaskRuntimeState'
import { genericEditorRoutes } from '@/modules/scripts/scriptEditorRoutes'
import ConfigEditor from './ConfigEditor.vue'
import NotifyBlock from '@/plugin-panel/blocks/NotifyBlock.vue'
import * as editorModule from './useDeclarativeConfigEditor'
import { useSaveQueue } from '@/core/config/useSaveQueue'
import type { SettingsValues } from '@/core/plugins/usePluginSettingsDraft'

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
        getLogger: () => ({ info: vi.fn(), error: vi.fn(), warn: vi.fn() }),
        openFile: vi.fn(),
        windowFocus: vi.fn(),
      },
    })
  )
})
vi.mock('@/core/services/useAudioPlayer', () => ({ useAudioPlayer: () => ({ playSound: vi.fn() }) }))
vi.mock('@/core/ui/DocLink.vue', () => ({ default: { render: () => null } }))
vi.mock('@/modules/plan/components/PlanHeader.vue', () => ({
  default: defineComponent(() => () => h('plan-header')),
}))
vi.mock('@/modules/plan/components/PlanSelector.vue', () => ({ default: () => null }))
vi.mock('@/modules/plan/tables/UniversalPlanTable.vue', () => ({
  __esModule: true,
  default: defineComponent(() => () => h('plan-table')),
}))
vi.mock('@/modules/plan/components/PlanConfig.vue', () => ({
  default: defineComponent(
    (_, { slots }) =>
      () =>
        h('section', slots.default?.())
  ),
}))
vi.mock('@/plugin-panel/widgets/GameBindingFields.vue', () => ({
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
vi.mock('@/core/websocket/subscriptions', () => ({
  subscribe: vi.fn((filter, handler) => {
    const key = String(wsHandlers.size + 1)
    wsHandlers.set(key, { filter, handler })
    return key
  }),
  unsubscribe: vi.fn((key: string) => wsHandlers.delete(key)),
}))
vi.mock('@/core/websocket/connection', () => ({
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
vi.mock('@/plugin-panel/runtime/hostRuntime', () => ({
  loadPluginPanelComponent: hostRuntimeMock.load,
  acquirePluginStyles: hostRuntimeMock.acquireStyles,
}))
vi.mock('@/core/lifecycle/useAppLifecycle', () => ({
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
  vi.spyOn(message, 'info').mockImplementation(vi.fn())
  vi.spyOn(message, 'success').mockImplementation(vi.fn())
  vi.spyOn(message, 'warning').mockImplementation(vi.fn())
  vi.spyOn(message, 'error').mockImplementation(vi.fn())
  vi.spyOn(Service, 'getPluginRegistryApiPluginRegistryGetPost').mockResolvedValue({
    code: 200,
    order: [],
    data: {},
  })
  vi.spyOn(Service, 'getScriptLockApiScriptsLockPost').mockImplementation(
    () => new CancelablePromise(resolve => resolve({ code: 200, locked: false }))
  )
})
let mountedEditor: Awaited<ReturnType<typeof editorView>> | undefined

async function mountEditor(path: string) {
  mountedEditor = await editorView(path, client)
  mountedEditor.mount()
  return mountedEditor
}

afterEach(() => {
  mountedEditor?.app.unmount()
  mountedEditor = undefined
  disposeTaskRuntimeState()
  wsHandlers.clear()
  client.clear()
  queryClient.clear()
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

function registerDemoPlugin(planConfigType?: string) {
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
          planConfigType,
          supportsDesktopSession: false,
          hasAccountField: false,
          hasPasswordField: false,
          userConfigHints: { info: [{ field: 'mode', options: [{ value: 'shared' }] }] },
        },
      },
    },
  })
}

function nativeDetail(id: string, mode: 'config' | 'view', source = 'independent') {
  const isUser = id === 'u' || id === 'v'
  if (!isUser) registerDemoPlugin()
  const supported_modes = [mode === 'view' ? TaskMode.SCRIPT_VIEW : TaskMode.SCRIPT_CONFIG]
  return detail(
    id,
    { info: { supported_modes, ...(isUser && { mode: source }) } },
    {
      info: [
        { field: 'supported_modes', editable: false },
        ...(isUser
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
    .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
    .mockResolvedValue({ code: 200, triggerTasks: { 'action.open_folder': 'header-task' } })
  vi.spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost').mockResolvedValue({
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
        scriptId: 's',
        data: { action: { open_folder: true } },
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
    expect(await currentEditor.save()).toBe(true)
    await vi.waitFor(() => expect(currentEditor.draft.dirtyCount.value).toBe(0))
    expect(message.success).not.toHaveBeenCalled()
  }
  return { html, edit, save, editor: currentEditor }
}

it.each([
  ['first weekly', '/plans', 'Weekly', 5],
  ['deep-linked rotation', '/plans?planId=B', 'Rotate', 4],
  ['all control', '/plans', 'ALL', 7],
] as const)(
  'selected plan schedule: %s uses persisted mode and cycle on entry',
  async (_label, route, mode, rotateDays) => {
    const selected = route.includes('planId=B') ? 'B' : 'A'
    const rows: PlanGetOut = {
      code: 200,
      index: ['A', 'B'].map(uid => ({ uid, type: 'UniversalPlanConfig' })),
      data: {
        A: {
          Info: {
            Name: 'Plan A',
            Mode: selected === 'A' ? mode : 'Weekly',
            RotateDays: selected === 'A' ? rotateDays : 9,
          },
        },
        B: {
          Info: {
            Name: 'Plan B',
            Mode: selected === 'B' ? mode : 'ALL',
            RotateDays: selected === 'B' ? rotateDays : 7,
          },
        },
      },
    }
    vi.spyOn(Service, 'getPlanApiPlanGetPost').mockResolvedValue(rows)
    const update = vi.spyOn(Service, 'updatePlanApiPlanUpdatePost').mockResolvedValue({ code: 200 })
    const view = await mountEditor(route)
    await vi.waitFor(() => expect(view.find('plan-header')?.props['active-plan-id']).toBe(selected))
    const table = view.find('plan-table')!
    const header = view
      .all()
      .find(node => 'current-mode' in node.props && 'rotate-days' in node.props)!
    expect(table.props['table-data']).toMatchObject(rows.data[selected]!)
    expect({
      mode: header.props['current-mode'],
      rotateDays: header.props['rotate-days'],
      tableMode: table.props['current-mode'],
    }).toEqual({ mode, rotateDays, tableMode: mode })
    expect(update).not.toHaveBeenCalled()
  }
)

it('selected plan schedule: migrated config uses lower-case stored mode and cycle', async () => {
  registerDemoPlugin('Demo15PlanConfig')
  const plan = detail('A', { info: { name: 'Migrated plan', mode: 'Rotate', rotate_days: 6 } }, {})
  vi.spyOn(Service, 'getPlanApiPlanGetPost').mockResolvedValue({
    ...plan,
    index: [{ uid: 'A', type: 'Demo15PlanConfig' }],
  })
  const update = vi.spyOn(Service, 'updatePlanApiPlanUpdatePost').mockResolvedValue({ code: 200 })
  const view = await mountEditor('/plans')
  await vi.waitFor(() => expect(view.find('plan-header')?.props['active-plan-id']).toBe('A'))
  const header = view
    .all()
    .find(node => 'current-mode' in node.props && 'rotate-days' in node.props)!
  expect({ mode: header.props['current-mode'], rotateDays: header.props['rotate-days'] }).toEqual({
    mode: 'Rotate',
    rotateDays: 6,
  })
  expect(update).not.toHaveBeenCalled()
})

it('selected plan schedule: externally removed plan refresh selects replacement schedule', async () => {
  const initial: PlanGetOut = {
    code: 200,
    index: [{ uid: 'A', type: 'UniversalPlanConfig' }],
    data: { A: { Info: { Name: 'Old plan', Mode: 'ALL', RotateDays: 7 } } },
  }
  const replacement: PlanGetOut = {
    code: 200,
    index: [{ uid: 'B', type: 'UniversalPlanConfig' }],
    data: { B: { Info: { Name: 'New plan', Mode: 'Rotate', RotateDays: 5 } } },
  }
  const get = vi
    .spyOn(Service, 'getPlanApiPlanGetPost')
    .mockResolvedValueOnce(initial)
    .mockResolvedValueOnce({ code: 404, index: [], data: {} })
    .mockResolvedValueOnce(replacement)
  const update = vi.spyOn(Service, 'updatePlanApiPlanUpdatePost').mockResolvedValue({ code: 200 })
  const view = await mountEditor('/plans')
  await vi.waitFor(() => expect(view.find('plan-table')).toBeDefined())
  await fire(view.find('plan-table')!, 'handle-plan-change', 'Info.Mode', 'ALL', true)
  await vi.waitFor(() => expect(view.find('plan-header')?.props['active-plan-id']).toBe('B'))
  expect(get.mock.calls.map(([params]) => params)).toEqual([{}, { planId: 'A' }, {}])
  expect(update).toHaveBeenCalledOnce()
  const table = view.find('plan-table')!
  const header = view
    .all()
    .find(node => 'current-mode' in node.props && 'rotate-days' in node.props)!
  expect(table.props['table-data']).toMatchObject(replacement.data.B!)
  expect({
    mode: header.props['current-mode'],
    rotateDays: header.props['rotate-days'],
    tableMode: table.props['current-mode'],
  }).toEqual({ mode: 'Rotate', rotateDays: 5, tableMode: 'Rotate' })
})

it('selected plan schedule: ordinary deletion already synchronizes replacement', async () => {
  const rows: PlanGetOut = {
    code: 200,
    index: ['A', 'B'].map(uid => ({ uid, type: 'UniversalPlanConfig' })),
    data: {
      A: { Info: { Name: 'Old plan', Mode: 'ALL', RotateDays: 7 } },
      B: { Info: { Name: 'New plan', Mode: 'Weekly', RotateDays: 3 } },
    },
  }
  vi.spyOn(Service, 'getPlanApiPlanGetPost').mockResolvedValue(rows)
  const remove = vi.spyOn(Service, 'deletePlanApiPlanDeletePost').mockResolvedValue({ code: 200 })
  const update = vi.spyOn(Service, 'updatePlanApiPlanUpdatePost').mockResolvedValue({ code: 200 })
  const view = await mountEditor('/plans')
  await vi.waitFor(() => expect(view.find('plan-header')?.props['active-plan-id']).toBe('A'))
  const deletePlan = view.find('plan-header')!.props['remove-plan'] as (
    uid: string
  ) => Promise<void>
  await deletePlan('A')
  await vi.waitFor(() => expect(view.find('plan-header')?.props['active-plan-id']).toBe('B'))
  const header = view
    .all()
    .find(node => 'current-mode' in node.props && 'rotate-days' in node.props)!
  expect({ mode: header.props['current-mode'], rotateDays: header.props['rotate-days'] }).toEqual({
    mode: 'Weekly',
    rotateDays: 3,
  })
  expect(remove).toHaveBeenCalledExactlyOnceWith({ planId: 'A' })
  expect(update).not.toHaveBeenCalled()
})

it.each(['UniversalPlanConfig', 'Demo15PlanConfig'])(
  '%s 详情返回 404 时先移除失效选择，再用新列表选择计划',
  async type => {
    registerDemoPlugin('Demo15PlanConfig')
    const list = (planType: string, ...ids: string[]): PlanGetOut => ({
      code: 200,
      index: ids.map(uid => ({ uid, type: planType })),
      data: Object.fromEntries(ids.map(uid => [uid, {}])),
    })
    const refresh = deferred<PlanGetOut>()
    const get = vi
      .spyOn(Service, 'getPlanApiPlanGetPost')
      .mockResolvedValueOnce(list(type, 'A', 'C'))
      .mockResolvedValueOnce({ code: 404, index: [], data: {} })
      .mockReturnValueOnce(refresh.promise)
    vi.spyOn(Service, 'updatePlanApiPlanUpdatePost').mockResolvedValue({ code: 200 })
    const view = await mountEditor('/plans')
    if (type === 'UniversalPlanConfig') {
      // 通用表保存后回读，专项编辑器挂载时直接请求详情。
      await vi.waitFor(() => expect(view.find('plan-table')).toBeDefined())
      await fire(view.find('plan-table')!, 'handle-plan-change', 'Info.Mode', 'ALL', true)
    }
    await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(3))
    expect(get.mock.calls.map(([params]) => params)).toEqual([{}, { planId: 'A' }, {}])
    const header = () => view.find('plan-header')!.props
    expect(header()['active-plan-id']).toBe('')
    expect(header()['plan-list']).toMatchObject([{ id: 'C' }])
    expect(message.warning).toHaveBeenCalledOnce()
    refresh.resolve(list('UniversalPlanConfig', 'B'))
    await vi.waitFor(() => expect(header()['active-plan-id']).toBe('B'))
  }
)

describe('Demo15 配置编辑器', () => {
  const scriptPath = '/scripts/s/edit/plugin/Demo15'
  const userPath = '/scripts/s/users/u/edit/plugin/Demo15'
  const subPagePath = `${scriptPath}/page/extra`
  type ScriptResponse = Awaited<ReturnType<typeof Service.getScriptApiScriptsGetPost>>
  const refreshEditor = () => client.refetchQueries({ queryKey: ['declarative-config'] })
  const mockScriptWrite = () =>
    vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost').mockResolvedValue({ code: 200 })
  const pressSaveShortcut = () =>
    window.dispatchEvent(Object.assign(new Event('keydown'), { key: 's', ctrlKey: true }))

  it('继承改独立时名称和游戏设备一起保存，放弃不写，校验失败保留草稿', async () => {
    const state = detail(
      'u',
      { info: { name: 'Account' }, game: { game_id: '@parent' } },
      { info: [{ field: 'name', editable: true }], game: [{ field: 'game_id', editable: true }] }
    )
    const read = vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue(state)
    const write = vi
      .spyOn(Service, 'updateUserApiScriptsUserUpdatePost')
      .mockResolvedValueOnce({ code: 422, fieldErrors: { 'game.device_id': 'wrong device' } })
      .mockResolvedValue({ code: 200 })
    const { editor } = await render(userPath)
    const game = { game_id: 'new-game', device_id: 'new-device' }
    editor.gameBinding.update(game)
    editor.gameBinding.update({ game_id: '@parent', device_id: '-' })
    expect(editor.draft.dirtyCount.value).toBe(0)
    editor.gameBinding.update(game)
    editor.draft.discard()
    expect(editor.gameBinding.value).toMatchObject({ game_id: '@parent', device_id: '-' })
    expect(write).not.toHaveBeenCalled()

    editor.draft.update('info', 'name', 'Renamed')
    editor.gameBinding.update(game)
    expect(await editor.save()).toBe(false)
    expect(write).toHaveBeenCalledExactlyOnceWith({
      scriptId: 's',
      userId: 'u',
      data: { info: { name: 'Renamed' }, game },
    })
    expect(editor.draft.errors.value['game.device_id']).toBe('wrong device')
    expect(editor.gameBinding.value).toMatchObject(game)
    const saved = structuredClone(state)
    saved.data.u.info.name = 'Renamed'
    saved.data.u.game = game
    read.mockResolvedValue(saved)
    expect(await editor.save()).toBe(true)
    expect(write).toHaveBeenCalledTimes(2)
    expect(editor.draft.dirtyCount.value).toBe(0)
  })

  it.each([false, true])(
    '后台换绑不拼接旧设备，回读期间的新选择需要核对（%s）',
    async duringRead => {
      const state = detail(
        's',
        { game: { game_id: 'A', device_id: '-' } },
        {
          game: [
            { field: 'game_id', editable: true },
            { field: 'device_id', editable: true },
          ],
        }
      )
      const read = vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(state)
      const write = vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      const mount = vi.spyOn(editorModule, 'useDeclarativeConfigEditor')
      await mountEditor(scriptPath)
      const editor = mount.mock.results[0].value as ReturnType<typeof useEditor>
      await vi.waitFor(() => expect(editor.gameBinding.value.game_id).toBe('A'))
      const chosen = { game_id: 'A', device_id: 'device-of-A' }
      if (!duringRead) editor.gameBinding.update(chosen)
      const fresh = structuredClone(state)
      fresh.data.s.game.game_id = 'B'
      const pending = deferred<ScriptResponse>()
      read.mockReturnValueOnce(pending.promise)
      const reading = editor.reload()
      await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2))
      if (duringRead) editor.gameBinding.update(chosen)
      expect(editor.draft.dirtyCount.value).toBe(1)
      pending.resolve(fresh)
      await reading
      if (duringRead) {
        expect(editor.gameBinding.value).toMatchObject(chosen)
        expect(editor.canSave.value).toBe(false)
        expect(editor.draft.review.has('game.game_id')).toBe(true)
        editor.draft.discardField('game', 'game_id')
      }
      expect(editor.gameBinding.value).toMatchObject({ game_id: 'B', device_id: '-' })
      expect(editor.draft.dirtyCount.value).toBe(0)
      expect(write).not.toHaveBeenCalled()
    }
  )

  it('复位旧的不可用目标时显式提交空绑定，不回传只读提示', async () => {
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(
      detail(
        's',
        { game: { game_id: '-', device_id: '-', unavailable_reason: 'gone' } },
        {
          game: [
            { field: 'game_id', editable: true },
            { field: 'device_id', editable: true },
          ],
        }
      )
    )
    const write = mockScriptWrite()
    const { editor } = await render(scriptPath)
    const game = { game_id: '-', device_id: '-' }
    editor.gameBinding.update(game)
    expect(await editor.save()).toBe(true)
    expect(write).toHaveBeenCalledExactlyOnceWith({ scriptId: 's', data: { game } })
  })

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
    const submit = vi.spyOn(Service, 'updateUserApiScriptsUserUpdatePost').mockResolvedValue({
      code: 200,
      triggerTasks: { 'action.open_config_folder': 'folder-task' },
    })
    vi.spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost').mockResolvedValue({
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
          scriptId: 's',
          userId: 'u',
          data: { action: { open_config_folder: true } },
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

  it.each(['form', 'blocks', 'panel'])(
    '账号通知开关立即保存整页，回读后更新渠道权限（%s）',
    async mode => {
      const state = detail(
        'u',
        {
          info: { name: 'Account' },
          notify: { enabled: false, to_address: '', if_send_mail: false },
        },
        {
          info: [{ field: 'name', component: 'input', editable: true }],
          notify: [
            { field: 'enabled', component: 'switch', editable: true },
            { field: 'to_address', component: 'input', editable: false },
            { field: 'if_send_mail', component: 'switch', editable: false },
          ],
        }
      )
      let mountedPanel: PluginPanelContext | undefined
      if (mode === 'panel') {
        hostRuntimeMock.load.mockResolvedValue(
          defineComponent({
            props: { panel: { type: Object, required: true } },
            setup(props) {
              const panel = usePanel(props.panel as PluginPanelContext, { checkpoint: true })
              mountedPanel = panel
              return () => h(NotifyBlock, { panel })
            },
          })
        )
      }
      const read = vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockImplementation(
        () =>
          new CancelablePromise(resolve => {
            const doc = structuredClone(state)
            for (const hint of doc.data.u!.ui.hints!.notify!) {
              if (hint.field !== 'enabled') hint.editable = Boolean(doc.data.u!.notify!.enabled)
            }
            resolve({
              ...doc,
              editor: {
                ...doc.editor,
                ...(mode === 'panel' && { frontendSurfaces: { user: wheel } }),
                ...(mode === 'blocks' && {
                  blocks: [{ kind: 'declarative' as const, groups: ['info', 'notify'] }],
                }),
              },
            })
          })
      )
      const writes: SettingsValues[] = []
      function update(data: SettingsValues) {
        writes.push(data)
        Object.assign(state.data.u!.info!, data.info)
        Object.assign(state.data.u!.notify!, data.notify)
        return { code: 200 }
      }
      vi.spyOn(Service, 'updateUserApiScriptsUserUpdatePost').mockImplementation(
        ({ data }) => new CancelablePromise(resolve => resolve(update(data as SettingsValues)))
      )
      vi.spyOn(axios, 'request').mockImplementation(async config => ({
        status: 200,
        data: update((config.data as { data: SettingsValues }).data),
      }))
      const view = await mountEditor(userPath)
      const address = () =>
        view
          .all()
          .filter(n => n.tag === 'input')
          .at(-1)!
      await vi.waitFor(() => expect(view.find('button', 'core.comp.disabled')).toBeDefined())
      expect(address().props.disabled).toBe(true)
      const info = { name: 'Edited' }
      if (mountedPanel)
        await mountedPanel.saveConfig([{ group: 'info', field: 'name', value: info.name }], 'draft')
      else await fire(view.find('input')!, 'onUpdate:value', info.name)
      await view.click('core.comp.disabled')
      await vi.waitFor(() => expect(address().props.disabled).toBe(false))
      expect(writes).toEqual([{ info, notify: { enabled: true } }])
      await fire(address(), 'onUpdate:value', 'demo@example.invalid')
      await fire(address(), 'onBlur')
      expect(writes).toHaveLength(1)
      await view.click('core.comp.enabled')
      await vi.waitFor(() => expect(address().props.disabled).toBe(true))
      expect(writes).toEqual([
        { info, notify: { enabled: true } },
        { notify: { enabled: false, to_address: 'demo@example.invalid' } },
      ])
      expect(read).toHaveBeenCalledTimes(3)
      if (mode !== 'panel') expect(view.find('input')!.props.value).toBe(info.name)
    }
  )

  it('通知整页提交失败后撤销开关，保留未保存的账号名和失败原因，不自动重试', async () => {
    const state = detail(
      'u',
      { info: { name: 'Account' }, notify: { enabled: false } },
      {
        info: [{ field: 'name', component: 'input', editable: true }],
        notify: [{ field: 'enabled', component: 'switch', editable: true }],
      }
    )
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue(state)
    const write = vi
      .spyOn(Service, 'updateUserApiScriptsUserUpdatePost')
      .mockResolvedValue({ code: 500, message: 'Network unavailable' })
    const view = await mountEditor(userPath)
    await vi.waitFor(() => expect(view.find('input')).toBeDefined())
    await fire(view.find('input')!, 'onUpdate:value', 'Unsaved')
    await view.click('core.comp.disabled')
    await vi.waitFor(() => expect(view.text()).toContain('Network unavailable'))
    await view.click('core.comp.enabled')
    expect(view.text()).toContain('Network unavailable')
    expect(write).toHaveBeenCalledWith(
      expect.objectContaining({
        data: { info: { name: 'Unsaved' }, notify: { enabled: true } },
      })
    )
    expect(view.find('input')!.props.value).toBe('Unsaved')
    expect(write).toHaveBeenCalledOnce()
  })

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
      await expectPath(subPagePath)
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
      expect(modal).not.toHaveBeenCalled()
      await switching
      expect(view.router.currentRoute.value.path).toBe(userPath)
      expect(panelMock.getPanel()).toBe(panel)

      slowRequest.resolve(Response.json({ code: 200 }))
      await vi.advanceTimersByTimeAsync(0)
      await expect(lateConfirmResult).resolves.toEqual({ confirmed: false })
      expect(modal).not.toHaveBeenCalled()

      const normalConfirm = panel.confirm({ message: 'normal confirm' })
      await vi.advanceTimersByTimeAsync(0)
      expect(modal).toHaveBeenCalledOnce()
      await modal.mock.lastCall![0].onOk!()
      await expect(normalConfirm).resolves.toEqual({ confirmed: true })
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      view.app.unmount()
      vi.useRealTimers()
      error.mockRestore()
    }
  })

  async function mountSubPageEditor() {
    const panelMock = mockPanelComponent()
    const subPage = { ...wheel, pageId: 'extra' }
    const script = detail(
      's',
      { info: { name: 'Script' } },
      { info: [{ field: 'name', editable: true }] }
    )
    const write = vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost').mockImplementation(
      ({ data }) =>
        new CancelablePromise(resolve => {
          Object.assign(script.data.s, data)
          resolve({ code: 200 })
        })
    )
    const response = {
      ...script,
      editor: {
        ...script.editor,
        frontendSurfaces: { script: wheel },
        extraPages: { extra: subPage },
      },
    }
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockImplementation(
      () => new CancelablePromise(resolve => resolve(structuredClone(response)))
    )
    const view = await mountEditor(scriptPath)
    await vi.waitFor(() => expect(panelMock.getPanel()?.mount.pageId).toBe(wheel.pageId))
    const edit = (value: string) =>
      panelMock.getPanel()!.saveConfig([{ group: 'info', field: 'name', value }], 'draft')
    async function startNavigation(destination: string) {
      const gate = deferred<boolean | string>()
      const check = vi.fn(() => gate.promise)
      const remove = view.router.beforeEach(check)
      const navigation = view.router.push(destination)
      await vi.waitFor(() => expect(check).toHaveBeenCalledOnce())
      remove()
      return (allow: boolean | string) => {
        gate.resolve(allow)
        return navigation
      }
    }
    return { view, write, edit, startNavigation, getPanel: panelMock.getPanel }
  }

  it('页头保存失败保留原因，重试成功和放弃后都回到已保存状态', async () => {
    const { view, write, edit, getPanel } = await mountSubPageEditor()
    const indicator = () => view.all().find(node => node.props['aria-keyshortcuts'])
    expect(indicator()).toBeUndefined()
    expect(view.text()).toContain('core.edit.saveStateClean')
    await edit('First')
    expect(view.text()).toContain('core.edit.saveStateDirty')
    expect(view.text()).toContain('core.edit.youHaveUnsavedChanges')
    expect(indicator()?.props['aria-label']).toBe(
      'core.edit.youHaveUnsavedChanges · core.plugins.save'
    )
    write.mockResolvedValueOnce({ code: 500, message: 'Network unavailable' })
    await fire(indicator()!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('Network unavailable'))
    expect(view.text()).toContain('core.edit.failed')
    expect(getPanel()!.values.value.info.name).toBe('First')
    expect(view.text()).not.toContain('core.plugins.unsavedOnLeave')
    await view.click('core.common.retry')
    await vi.waitFor(() => expect(view.text()).toContain('core.edit.saveStateClean'))
    expect(view.text()).not.toContain('Network unavailable')
    expect(indicator()).toBeUndefined()
    await edit('Second')
    expect(view.text()).toContain('core.edit.saveStateDirty')
    await view.click('core.edit.discardChanges')
    expect(getPanel()!.values.value.info.name).toBe('First')
    expect(view.text()).toContain('core.edit.saveStateClean')
    expect(write).toHaveBeenCalledTimes(2)
    expect(indicator()).toBeUndefined()
  })

  it('慢保存 200 毫秒后才显示进度，成功后持续显示已保存', async () => {
    const { view, write, edit } = await mountSubPageEditor()
    const pending = deferred<ConfigUpdateOut>()
    write.mockReturnValueOnce(pending.promise)
    try {
      await edit('Slow')
      vi.useFakeTimers()
      await view.click('core.plugins.save')
      await vi.advanceTimersByTimeAsync(199)
      expect(view.text()).not.toContain('core.edit.savingNow')
      await vi.advanceTimersByTimeAsync(1)
      expect(view.text()).toContain('core.edit.savingNow')
      pending.resolve({ code: 200 })
      await vi.advanceTimersByTimeAsync(0)
      expect(view.text()).toContain('core.edit.saveStateClean')
      await vi.advanceTimersByTimeAsync(1500)
      expect(view.text()).toContain('core.edit.saveStateClean')
      expect(write).toHaveBeenCalledOnce()
    } finally {
      pending.resolve({ code: 200 })
      vi.useRealTimers()
    }
  })

  it.each(['/scripts', subPagePath])(
    '导航到 %s 前等待目标页检查完成，只保存最后一次输入',
    async destination => {
      const { view, write, edit, startNavigation } = await mountSubPageEditor()
      await edit('First')
      const finish = await startNavigation(destination)
      await edit('Last')
      await finish(true)
      expect(view.router.currentRoute.value.path).toBe(destination)
      expect(write).toHaveBeenCalledExactlyOnceWith({
        scriptId: 's',
        data: { info: { name: 'Last' } },
      })
    }
  )

  it('目标页取消导航时保留最后一次输入，再次离页仍能保存', async () => {
    const { view, write, edit, getPanel, startNavigation } = await mountSubPageEditor()
    await edit('First')
    const finish = await startNavigation('/scripts')
    await edit('Last')
    await finish(false)
    expect(view.router.currentRoute.value.path).toBe(scriptPath)
    expect(write).not.toHaveBeenCalled()
    expect(getPanel()!.values.value.info.name).toBe('Last')
    await edit('After cancel')
    await view.router.push('/scripts')
    expect(write).toHaveBeenCalledExactlyOnceWith({
      scriptId: 's',
      data: { info: { name: 'After cancel' } },
    })
  })

  it('切页写入失败后拦截已经发起的返回，新点击可以重试', async () => {
    const { view, write, edit, startNavigation } = await mountSubPageEditor()
    const pending = deferred<ConfigUpdateOut>()
    try {
      await edit('Pending')
      write.mockReturnValueOnce(pending.promise)
      const first = view.router.push(subPagePath)
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      const finish = await startNavigation('/scripts')
      pending.resolve({ code: 500, message: 'Offline' })
      await first
      await finish(true)
      expect(write).toHaveBeenCalledOnce()
      expect(view.router.currentRoute.value.path).toBe(scriptPath)
      await view.router.push('/scripts')
      expect(write).toHaveBeenCalledTimes(2)
      expect(view.router.currentRoute.value.path).toBe('/scripts')
    } finally {
      pending.resolve({ code: 500 })
    }
  })

  it.each([
    {
      title: '检查目标页期间手动保存失败，停止切页且不重试',
      destination: subPagePath,
      retryPath: subPagePath,
      fieldError: 'Invalid name',
    },
    {
      title: '检查后重定向 遇到手动保存失败不重发，用户可重新离开',
      destination: subPagePath,
      redirect: '/scripts',
    },
    {
      title: '同一路由切换配置 遇到手动保存失败不重发，用户可重新离开',
      destination: '/scripts/other/edit/plugin/Demo15',
    },
  ])('$title', async ({ destination, redirect, retryPath = '/scripts', fieldError }) => {
    const { view, write, edit, getPanel, startNavigation } = await mountSubPageEditor()
    const finish = await startNavigation(destination)
    await edit('Bad')
    const fieldErrors = fieldError ? { 'info.name': fieldError } : undefined
    write.mockResolvedValueOnce({ code: 422, message: 'Invalid', fieldErrors })
    await view.click('core.plugins.save')
    await vi.waitFor(() => {
      if (fieldError) expect(getPanel()!.fieldErrors.value['info.name']).toBe(fieldError)
      else expect(view.text()).toContain('Invalid')
    })
    await finish(redirect ?? true)
    expect(write).toHaveBeenCalledOnce()
    expect(view.router.currentRoute.value.path).toBe(scriptPath)
    expect(getPanel()!.values.value.info.name).toBe('Bad')
    await edit('Fixed')
    await view.router.push(retryPath)
    expect(view.router.currentRoute.value.path).toBe(retryPath)
    expect(write).toHaveBeenCalledTimes(2)
  })

  it('复用手动保存后只提交离页守卫新增的修改', async () => {
    const { view, write, edit, getPanel } = await mountSubPageEditor()
    const saving = deferred<ConfigUpdateOut>()
    const guard = vi.fn(async () => (await edit('After guard')).ok)
    try {
      write.mockReturnValueOnce(saving.promise)
      await edit('First')
      getPanel()!.registerBeforeLeave!(guard)
      await view.click('core.plugins.save')
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      const changing = view.router.push(subPagePath)
      await new Promise<void>(resolve => setTimeout(resolve, 0))
      saving.resolve({ code: 200 })
      await changing
      expect(guard).toHaveBeenCalledOnce()
      expect(write).toHaveBeenCalledTimes(2)
      expect(write).toHaveBeenLastCalledWith({
        scriptId: 's',
        data: { info: { name: 'After guard' } },
      })
      expect(view.router.currentRoute.value.path).toBe(subPagePath)
    } finally {
      saving.resolve({ code: 200 })
    }
  })

  it('主编辑页与子页双向切换先保存，守卫拦截时不写入，无修改时不重提', async () => {
    const createEditor = vi.spyOn(editorModule, 'useDeclarativeConfigEditor')
    const { view, write, edit, getPanel } = await mountSubPageEditor()
    await edit('Draft')
    getPanel()!.openPage('extra')
    await vi.waitFor(() => expect(getPanel()?.mount.pageId).toBe('extra'))
    expect(write).toHaveBeenCalledExactlyOnceWith({
      scriptId: 's',
      data: { info: { name: 'Draft' } },
    })
    const extraPanel = getPanel()!
    expect(extraPanel.values.value.info?.name).toBe('Draft')
    await edit('Updated')
    const allow = vi.fn().mockReturnValueOnce(false).mockReturnValue(true)
    extraPanel.registerBeforeLeave!(allow)
    await view.router.push(scriptPath)
    expect(view.router.currentRoute.value.path).toBe(subPagePath)
    expect(getPanel()).toBe(extraPanel)
    expect(write).toHaveBeenCalledOnce()
    extraPanel.back()
    await vi.waitFor(() => expect(getPanel()?.mount.pageId).toBe(wheel.pageId))
    expect(getPanel()!.values.value.info?.name).toBe('Updated')
    expect(write).toHaveBeenLastCalledWith({ scriptId: 's', data: { info: { name: 'Updated' } } })
    await view.router.push(subPagePath)
    expect(createEditor).toHaveBeenCalledOnce()
    await view.router.push('/scripts')
    expect(write).toHaveBeenCalledTimes(2)
  })

  it('离开时在放弃确认中显示失败原因，选择继续编辑保留草稿', async () => {
    const confirm = vi.fn().mockResolvedValue(false)
    vi.spyOn(confirmation, 'useConfirm').mockReturnValue({ confirm, alert: vi.fn() })
    const { view, write, edit, getPanel } = await mountSubPageEditor()
    write.mockResolvedValueOnce({ code: 500, message: 'Network unavailable' })
    await edit('Draft')
    await view.router.push('/scripts')
    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({ description: 'Network unavailable' })
    )
    expect(message.error).not.toHaveBeenCalled()
    expect(view.router.currentRoute.value.path).toBe(scriptPath)
    expect(getPanel()!.values.value.info.name).toBe('Draft')
  })

  it('切换子页保存失败时留在原页，保留字段错误，不弹离页放弃确认', async () => {
    const confirm = vi.fn().mockResolvedValue(true)
    vi.spyOn(confirmation, 'useConfirm').mockReturnValue({ confirm, alert: vi.fn() })
    const { view, write, edit, getPanel } = await mountSubPageEditor()
    write.mockResolvedValueOnce({
      code: 422,
      message: 'Invalid',
      fieldErrors: { 'info.name': 'Invalid name' },
    })
    await edit('Bad')
    await view.router.push(subPagePath)
    expect(view.router.currentRoute.value.path).toBe(scriptPath)
    expect(getPanel()!.values.value.info.name).toBe('Bad')
    expect(getPanel()!.fieldErrors.value['info.name']).toBe('Invalid name')
    expect(confirm).not.toHaveBeenCalled()
    await edit('Fixed')
    await view.router.push(subPagePath)
    expect(view.router.currentRoute.value.path).toBe(subPagePath)
    expect(write).toHaveBeenCalledTimes(2)
  })

  it.each(['关窗', '离页'])('%s等待旧面板子组件的独立队列写入', async action => {
    const { view, getPanel, write } = await mountSubPageEditor()
    const binding = useSaveQueue()
    const gate = deferred<void>()
    const saveBinding = () => binding.enqueue(() => gate.promise, 'game')
    const finished = vi.fn()
    try {
      if (action === '关窗') void saveBinding()
      const guard = vi.fn(() => {
        if (action === '离页') void saveBinding()
        return true
      })
      getPanel()!.registerBeforeLeave!(guard)
      const leaving = action === '关窗' ? prepareAppClose() : view.router.push('/scripts')
      void leaving.then(finished)
      await new Promise<void>(resolve => setTimeout(resolve, 0))
      expect(guard).toHaveBeenCalledTimes(action === '关窗' ? 0 : 1)
      expect(finished).not.toHaveBeenCalled()
      gate.resolve()
      if (action === '关窗') await expect(leaving).resolves.toBe(true)
      else await expect(leaving).resolves.toBeUndefined()
      expect(write).not.toHaveBeenCalled()
    } finally {
      gate.resolve()
    }
  })

  it('切页期间 Ctrl+S 和关窗共用一次提交和离页守卫', async () => {
    const { view, write, edit, getPanel } = await mountSubPageEditor()
    const gate = deferred<boolean>()
    const guard = vi.fn(() => gate.promise)
    try {
      await edit('Pending')
      getPanel()!.registerBeforeLeave!(guard)
      const changing = view.router.push(subPagePath)
      await vi.waitFor(() => expect(guard).toHaveBeenCalledOnce())
      pressSaveShortcut()
      const closing = prepareAppClose()
      expect(write).not.toHaveBeenCalled()
      gate.resolve(true)
      await changing
      expect(write).toHaveBeenCalledOnce()
      await expect(closing).resolves.toBe(true)
      await vi.waitFor(() => expect(getPanel()?.mount.pageId).toBe('extra'))
      expect(guard).toHaveBeenCalledOnce()
      expect(write).toHaveBeenCalledOnce()
    } finally {
      gate.resolve(false)
      cancelAppClose()
    }
  })

  it('切页等待中的手动保存失败，保留草稿且不重复写入', async () => {
    const { view, write, edit, getPanel } = await mountSubPageEditor()
    const saving = deferred<ConfigUpdateOut>()
    const guard = vi.fn(() => true)
    getPanel()!.registerBeforeLeave!(guard)
    write.mockReturnValueOnce(saving.promise)
    try {
      await edit('Bad')
      pressSaveShortcut()
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      const changing = view.router.push(subPagePath)
      await new Promise<void>(resolve => setTimeout(resolve, 0))
      saving.resolve({ code: 422, message: 'Invalid' })
      await changing
      expect(guard).not.toHaveBeenCalled()
      expect(view.router.currentRoute.value.path).toBe(scriptPath)
      expect(getPanel()!.values.value.info.name).toBe('Bad')
      expect(write).toHaveBeenCalledOnce()
    } finally {
      saving.resolve({ code: 422, message: 'Invalid' })
    }
  })

  it.each([false, true])(
    '后台回读中可点击保存，回读结束后按最新权限提交（锁定 %s）',
    async locked => {
      const state = detail(
        's',
        { info: { name: 'old' } },
        { info: [{ field: 'name', component: 'input' }] }
      )
      const refresh = deferred<ScriptResponse>()
      const read = vi
        .spyOn(Service, 'getScriptApiScriptsGetPost')
        .mockResolvedValueOnce(state)
        .mockImplementationOnce(() => refresh.promise)
        .mockResolvedValue(state)
      const write = mockScriptWrite()
      const view = await mountEditor(scriptPath)
      try {
        await vi.waitFor(() => expect(view.find('input')).toBeDefined())
        const reading = refreshEditor()
        await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2))
        await fire(view.find('input')!, 'onUpdate:value', 'new')
        expect(view.find('button', 'core.plugins.save')!.props.disabled).toBe(false)
        await view.click('core.plugins.save')
        await vi.waitFor(() =>
          expect(view.all().some(node => node.props['aria-busy'] === true)).toBe(true)
        )
        expect(write).not.toHaveBeenCalled()
        refresh.resolve({ ...state, editor: { ...state.editor, locked } })
        await reading
        await vi.waitFor(() =>
          expect(view.all().some(node => node.props['aria-busy'] === true)).toBe(false)
        )
        if (locked) {
          expect(write).not.toHaveBeenCalled()
          expect(view.find('input')!.props.value).toBe('new')
          expect(view.text()).toContain('core.plugins.readOnly')
        } else {
          expect(write).toHaveBeenCalledExactlyOnceWith({
            scriptId: 's',
            data: { info: { name: 'new' } },
          })
        }
      } finally {
        refresh.resolve(state)
      }
    }
  )

  it('连续修改 100 次后 Ctrl+S 只提交一次，放弃和离开都从新基线计算', async () => {
    const state = detail(
      's',
      { info: { name: 'old', notes: 'before' } },
      {
        info: [
          { field: 'name', component: 'input' },
          { field: 'notes', component: 'input' },
        ],
      }
    )
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockImplementation(
      () => new CancelablePromise(resolve => resolve(structuredClone(state)))
    )
    const write = vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost').mockImplementation(
      ({ data }) =>
        new CancelablePromise(resolve => {
          if ('info' in data) Object.assign(state.data.s!.info!, data.info)
          resolve({ code: 200 })
        })
    )
    const view = await mountEditor(scriptPath)
    await vi.waitFor(() => expect(view.find('input')).toBeDefined())
    const name = view.find('input')!
    for (let i = 0; i < 100; i++) {
      await fire(name, 'onUpdate:value', String(i))
      await fire(name, 'onBlur')
    }
    expect(write).not.toHaveBeenCalled()
    expect(name.props.disabled).toBe(false)
    expect(view.text()).toContain('core.plugins.unsavedOnLeave')
    for (let i = 0; i < 2; i++) {
      const event = Object.assign(new Event('keydown', { cancelable: true }), {
        key: 's',
        ctrlKey: true,
      })
      window.dispatchEvent(event)
      expect(event.defaultPrevented).toBe(true)
    }
    await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
    await vi.waitFor(() => expect(name.props.disabled).toBe(false))
    expect(view.router.currentRoute.value.path).toBe(scriptPath)
    await fire(name, 'onUpdate:value', 'cancel')
    await view.click('core.edit.discardChanges')
    expect(name.props.value).toBe('99')
    const notes = view.all().find(node => node.props.value === 'before')!
    await fire(notes, 'onUpdate:value', 'after')
    await view.router.push('/scripts')
    expect(write.mock.calls).toEqual([
      [{ scriptId: 's', data: { info: { name: '99' } } }],
      [{ scriptId: 's', data: { info: { notes: 'after' } } }],
    ])
  })

  it('切换运行方式后实时显示服务端分组，手动保存才提交', async () => {
    const state = detail(
      's',
      { Instance: { RunMode: 'cli' }, server: { Url: 'http://127.0.0.1:5073' } },
      {
        Instance: [{ field: 'RunMode', component: 'select' }],
        server: [{ field: 'Url', show_when: { 'Instance.RunMode': ['server'] } }],
      }
    )
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(state)
    const write = mockScriptWrite()
    const view = await mountEditor(scriptPath)
    await vi.waitFor(() => expect(view.find('select')).toBeDefined())
    expect(view.text()).not.toContain('Url')
    await fire(view.find('select')!, 'onUpdate:value', 'server')
    await vi.waitFor(() => expect(view.text()).toContain('Url'))
    expect(write).not.toHaveBeenCalled()
    await view.click('core.plugins.save')
    await vi.waitFor(() =>
      expect(write).toHaveBeenCalledWith({
        scriptId: 's',
        data: { Instance: { RunMode: 'server' } },
      })
    )
  })

  it.each([
    ['user', true, true],
    ['user', false, false],
    ['script', true, undefined],
    ['script', false, false],
    ['setup', true, false],
    ['setup', false, undefined],
  ] as const)(
    '%s 字段（区块模式 %s）失焦只改草稿，保存后原页回读，离开时归档',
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
      const view = await mountEditor(
        mode === 'user'
          ? userPath
          : mode === 'setup'
            ? '/scripts/s/setup/plugin/Demo15'
            : scriptPath
      )

      await vi.waitFor(() => expect(view.find('input')).toBeDefined())
      const input = view.find('input')!
      const heading = view.find('h1')!
      await fire(input, 'onUpdate:value', 'new')
      expect(write).not.toHaveBeenCalled()
      await fire(input, 'onBlur')
      expect(write).not.toHaveBeenCalled()
      await view.click('core.plugins.save')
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
      expect(message.success).not.toHaveBeenCalled()
      await view.router.push('/scripts')
      expect(archive.mock.calls.map(([req]) => [req.userId, req.target])).toEqual([
        [mode === 'user' ? 'u' : null, 'native'],
        [mode === 'user' ? 'u' : null, 'mas'],
      ])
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
    const view = await mountEditor(scriptPath)
    const select = (value: string) =>
      view.all().find(node => node.tag === 'select' && node.props.value === value)!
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
    expect(view.find('button', 'core.plugins.save')?.props.disabled).toBe(true)
    await fire(select('cn-profile'), 'onUpdate:value', 'jp-profile')
    expect(view.find('p', 'core.plugins.optionUnavailable')).toBeUndefined()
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

  async function mountPanel(path = scriptPath) {
    const { getPanel } = mockPanelComponent()
    const view = await mountEditor(path)
    await vi.waitFor(() => expect(getPanel()).not.toBeNull())
    return { view, panel: getPanel()!, getPanel }
  }

  async function mountStageBlock() {
    const read = mockBlockScript(stageMount)
    return { read, ...(await mountPanel()) }
  }

  // 每次读取都是独立快照，测试可以修改返回数据或切换面板激活标识。
  function mockTaskScript(task: SettingsValues[string], activationId = wheel.activationId) {
    const state = detail(
      's',
      { task },
      {
        task: Object.keys(task).map(field => ({ field, editable: true })),
      }
    )
    const mount = { ...wheel, activationId }
    const response = {
      ...state,
      editor: { ...state.editor, frontendSurfaces: { script: mount } },
    }
    const read = vi
      .spyOn(Service, 'getScriptApiScriptsGetPost')
      .mockImplementation(
        () => new CancelablePromise(resolve => resolve(structuredClone(response)))
      )
    return { state: response, mount, read }
  }

  it('Ctrl+S 和动作只等待参与提交的异步编辑，离页守卫仍只在离页时运行', async () => {
    const { state: config } = mockTaskScript({ stage: 'old' })
    const write = mockScriptWrite()
    const { view, panel: raw } = await mountPanel()
    const candidates = deferred<string>()
    try {
      const panel = usePanel(raw, { checkpoint: true })
      const edit = (value: string) =>
        panel.saveConfig([{ group: 'task', field: 'stage', value }], panel.editPhase)
      const leave = vi.fn(() => true)
      const flush = vi.fn(async () => {
        await edit(await candidates.promise)
        return true
      })
      panel.registerBeforeLeave!(leave)
      const off = panel.registerBeforeLeave!(flush, { checkpoint: true })
      await edit('')
      pressSaveShortcut()
      await vi.waitFor(() => expect(flush).toHaveBeenCalledOnce())
      expect(write).not.toHaveBeenCalled()
      expect(leave).not.toHaveBeenCalled()
      config.data.s!.task!.stage = '1-7'
      candidates.resolve('1-7')
      await vi.waitFor(() =>
        expect(write).toHaveBeenCalledExactlyOnceWith({
          scriptId: 's',
          data: { task: { stage: '1-7' } },
        })
      )
      await nextTick()
      off()
      const block = vi.fn(() => false)
      const unblock = panel.registerBeforeLeave!(block, { checkpoint: true })
      expect(await panel.checkpoint!()).toBe(false)
      expect(block).toHaveBeenCalledOnce()
      expect(leave).not.toHaveBeenCalled()
      unblock()
      await view.router.push('/scripts')
      expect(leave).toHaveBeenCalledOnce()
      expect(write).toHaveBeenCalledOnce()
    } finally {
      candidates.resolve('1-7')
    }
  })

  it('面板动作前提交整组草稿，失败保留值并阻止动作，成功回读后才允许执行', async () => {
    const values = { task: { account: 'old', uid: '1', managed: false } }
    const config = detail('u', values, {
      task: ['account', 'uid', 'managed'].map(field => ({
        field,
        editable: true,
        description: field === 'uid' ? 'Bound role' : field,
      })),
    })
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockImplementation(
      () =>
        new CancelablePromise(resolve =>
          resolve(
            structuredClone({
              ...config,
              editor: { ...config.editor, frontendSurfaces: { user: wheel } },
            })
          )
        )
    )
    const writes: SettingsValues[] = []
    const sync = vi.fn()
    let reject = true
    vi.spyOn(axios, 'request').mockImplementation(async request => {
      const { data } = request.data as { data: SettingsValues }
      writes.push(data)
      if (reject)
        return {
          status: 200,
          data: {
            code: 422,
            message: 'invalid binding',
            fieldErrors: { 'task.uid': 'invalid uid' },
          },
        }
      if (data.task.managed) sync(values.task.account, values.task.uid)
      Object.assign(values.task, data.task)
      return { status: 200, data: { code: 200 } }
    })
    const { view, panel: raw } = await mountPanel(userPath)
    const panel = usePanel(raw, { checkpoint: true })
    const enable = async () => {
      if (!(await panel.checkpoint!())) return false
      return (await panel.saveConfig([{ group: 'task', field: 'managed', value: true }], 'commit'))
        .ok
    }
    await panel.saveConfig(
      [
        { group: 'task', field: 'account', value: 'new' },
        { group: 'task', field: 'uid', value: '2' },
      ],
      panel.editPhase
    )
    expect(writes).toEqual([])
    expect(await enable()).toBe(false)
    expect(sync).not.toHaveBeenCalled()
    expect(panel.fieldErrors.value['task.uid']).toBe('invalid uid')
    expect(view.text()).toContain('Bound role')
    expect(view.text()).toContain('invalid uid')
    expect(view.text()).not.toContain('core.plugins.unsavedOnLeave')
    expect(panel.values.value.task).toMatchObject({ account: 'new', uid: '2' })
    reject = false
    await panel.saveConfig([{ group: 'task', field: 'uid', value: '3' }], panel.editPhase)
    expect(view.text()).not.toContain('invalid uid')
    expect(await enable()).toBe(true)
    expect(sync).toHaveBeenCalledExactlyOnceWith('new', '3')
    expect(writes).toEqual([
      { task: { account: 'new', uid: '2' } },
      { task: { account: 'new', uid: '3' } },
      { task: { managed: true } },
    ])
    await view.router.push('/scripts')
    expect(writes).toHaveLength(3)
    expect(await panel.checkpoint!()).toBe(false)
  })

  it('提交一百个开关时独占表单，离开复用同一次写入', async () => {
    const keys = Array.from({ length: 100 }, (_, n) => 'flag' + n)
    const initial = Object.fromEntries(keys.map(key => [key, false]))
    const { read, state } = mockTaskScript({ ...initial, name: 'A' })
    const release = deferred<ConfigUpdateOut>()
    const write = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockImplementationOnce(() => release.promise)
      .mockResolvedValue({ code: 200 })
    const { view, panel: raw } = await mountPanel()
    try {
      const panel = usePanel(raw, { checkpoint: true })
      const edit = (field: string, value: string | boolean) =>
        panel.saveConfig([{ group: 'task', field, value }], panel.editPhase)
      for (const field of keys) await edit(field, true)
      await edit('name', 'B')
      expect(write).not.toHaveBeenCalled()
      expect(read).toHaveBeenCalledOnce()
      await view.click('core.plugins.save')
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      const submitted = { ...Object.fromEntries(keys.map(key => [key, true])), name: 'B' }
      expect(write).toHaveBeenCalledWith({ scriptId: 's', data: { task: submitted } })
      expect(await edit('name', 'A')).toMatchObject({ ok: false, code: 'read_only' })
      expect(panel.values.value.task!.name).toBe('B')
      state.data.s!.task = submitted
      const leaving = view.router.push('/scripts')
      release.resolve({ code: 200 })
      await leaving
      expect(write).toHaveBeenCalledOnce()
      expect(view.router.currentRoute.value.path).toBe('/scripts')
    } finally {
      release.resolve({ code: 200 })
    }
  })

  it.each(['手动保存', '离页'])('插件在%s等待异步编辑时重载，不放行中间值', async mode => {
    const { mount } = mockTaskScript({ stage: 'old' }, 'first')
    const write = mockScriptWrite()
    const { view, panel, getPanel } = await mountPanel()
    const wait = deferred<boolean>()
    try {
      const guard = vi.fn(() => wait.promise)
      panel.registerBeforeLeave!(guard, { checkpoint: true })
      await panel.saveConfig([{ group: 'task', field: 'stage', value: 'pending' }], 'draft')
      const leaving =
        mode === '离页' ? view.router.push('/scripts') : view.click('core.plugins.save')
      await vi.waitFor(() => expect(guard).toHaveBeenCalledOnce())
      mount.activationId = 'next'
      await refreshEditor()
      await leaving
      await vi.waitFor(() => expect(getPanel()?.mount.activationId).toBe('next'))
      expect(view.router.currentRoute.value.path).toBe(scriptPath)
      expect(write).not.toHaveBeenCalled()
      expect(getPanel()?.values.value.task?.stage).toBe('pending')
    } finally {
      wait.resolve(false)
    }
  })

  it('正式写入队列被占用时仍立即更新草稿，刷新无关字段不丢输入', async () => {
    const { panel } = await mountStageBlock()
    const gate = deferred<void>()

    try {
      void useSaveQueue().enqueue(() => gate.promise)

      // 没有本页待写项时，其他页面的队列不能阻塞空检查点。
      const ready = vi.fn()
      void panel.checkpoint!().then(ready)
      await vi.waitFor(() => expect(ready).toHaveBeenCalledWith(true))
      const result = panel.saveConfig([{ group: 'run', field: 'name', value: 'late' }], 'draft')
      expect(panel.values.value.run?.name).toBe('late')
      await refreshEditor()
      gate.resolve()
      expect(await result).toEqual({ ok: true })
      expect(panel.values.value.run?.name).toBe('late')
    } finally {
      gate.resolve()
    }
  })

  it.each(['unrelated', 'server', 'draft'])('显式提交排队时检查同字段变化（%s）', async source => {
    const commit = vi
      .spyOn(axios, 'request')
      .mockResolvedValue({ status: 200, data: { code: 200 } })
    const gate = deferred<void>()
    const { view, panel, read } = await mountStageBlock()

    try {
      const change = { group: 'run', field: 'name', value: 'queued' }
      await panel.saveConfig([change], 'draft')
      void useSaveQueue().enqueue(() => gate.promise)
      const saving = panel.saveConfig([change], 'commit')
      await nextTick()
      expect(view.all().some(node => node.props.inert === true)).toBe(true)
      expect(commit).not.toHaveBeenCalled()
      if (source === 'draft') {
        expect((await panel.saveConfig([{ ...change, value: source }], 'draft')).ok).toBe(true)
      } else {
        const fresh = structuredClone(await read.mock.results[0].value)
        if (source === 'server') fresh.data.s.run.name = source
        else fresh.data.s.info.name = source
        read.mockResolvedValueOnce(fresh)
        await refreshEditor()
      }
      gate.resolve()
      const conflict = source !== 'unrelated'
      expect((await saving).ok).toBe(!conflict)
      expect(commit).toHaveBeenCalledTimes(conflict ? 0 : 1)
      if (conflict) expect(panel.values.value.run.name).toBe(source)
      await vi.waitFor(() => expect(view.all().some(node => node.props.inert === true)).toBe(false))
    } finally {
      gate.resolve()
    }
  })

  it('无草稿的动作也等待后台回读，内容未变时继续执行', async () => {
    const refresh = deferred<ScriptResponse>()
    const { panel, read } = await mountStageBlock()

    const initial = await read.mock.results[0].value
    read.mockReturnValueOnce(refresh.promise)
    const reading = refreshEditor()
    await nextTick()
    const ready = panel.checkpoint!()
    // 让没有等待回读的实现先走完异步守卫。
    await new Promise(resolve => setTimeout(resolve, 0))
    refresh.resolve(initial)
    await reading
    expect(await ready).toBe(true)
  })

  it.each([false, true])('提交等回读，冲突阻止关窗（%s）', async conflict => {
    const refresh = deferred<ScriptResponse>()
    const write = vi.spyOn(axios, 'request').mockResolvedValue({ status: 200, data: { code: 200 } })
    const { panel, read } = await mountStageBlock()

    const change = { group: 'run', field: 'name', value: 'pending' }
    await panel.saveConfig([change], 'draft')
    const initial = await read.mock.results[0].value
    read.mockReturnValueOnce(refresh.promise)
    const reading = refreshEditor()
    await nextTick()
    const saving = panel.saveConfig([change], 'commit')
    const closing = prepareAppClose()
    const fresh = structuredClone(initial)
    if (conflict) fresh.data.s.run.name = 'server'
    refresh.resolve(fresh)
    await reading
    expect((await saving).ok).toBe(!conflict)
    await expect(closing).resolves.toBe(!conflict)
    expect(write).toHaveBeenCalledTimes(conflict ? 0 : 1)
    if (conflict) expect(panel.values.value.run.name).toBe('server')
  })

  it('会话面板显式提交等待异步回填，整页失败保留草稿和错误，省略阶段时整笔重试', async () => {
    const write = vi
      .spyOn(axios, 'request')
      .mockResolvedValueOnce({
        status: 200,
        data: {
          code: 422,
          message: 'Invalid',
          fieldErrors: { 'run.name': 'Invalid stage' },
        },
      })
      .mockResolvedValue({ status: 200, data: { code: 200 } })
    const { view, panel: raw, read } = await mountStageBlock()

    const candidates = deferred<string>()
    try {
      const panel = usePanel(raw, { checkpoint: true })
      const change = { group: 'run', field: 'name', value: '' }
      await fire(view.find('input')!, 'onUpdate:value', 'draft')
      const flush = vi.fn(
        async () =>
          (await panel.saveConfig([{ ...change, value: await candidates.promise }], 'draft')).ok
      )
      const off = panel.registerBeforeLeave!(flush, { checkpoint: true })
      const saving = panel.saveConfig([change], 'commit')
      await vi.waitFor(() => expect(flush).toHaveBeenCalledOnce())
      expect(write).not.toHaveBeenCalled()
      candidates.resolve('1-7')
      expect(await saving).toMatchObject({
        ok: false,
        fieldErrors: { 'run.name': 'Invalid stage' },
      })
      const data = { info: { name: 'draft' }, run: { name: '1-7' } }
      expect(write.mock.calls[0][0].data).toMatchObject({ data })
      expect(panel.values.value).toMatchObject(data)
      expect(panel.fieldErrors.value['run.name']).toBe('Invalid stage')
      off()
      const next = structuredClone(await read.mock.results[0].value)
      next.data.s.info.name = 'draft'
      next.data.s.run.name = '2-1'
      read.mockResolvedValueOnce(next)
      expect(await panel.saveConfig([{ ...change, value: '2-1' }])).toEqual({ ok: true })
      expect(write.mock.calls[1][0].data).toMatchObject({
        data: { ...data, run: { name: '2-1' } },
      })
      expect(panel.fieldErrors.value).toEqual({})
      expect(await panel.checkpoint!()).toBe(true)
      expect(write).toHaveBeenCalledTimes(2)
    } finally {
      candidates.resolve('1-7')
    }
  })

  it('旧面板显式提交与整页保存重叠，冻结期间拒绝编辑，回读后只提交剩余草稿', async () => {
    const request = deferred<{ status: number; data: { code: number } }>()
    const commit = vi.spyOn(axios, 'request').mockReturnValueOnce(request.promise)
    const write = mockScriptWrite()
    const { view, panel } = await mountStageBlock()

    try {
      const guard = vi.fn(() => true)
      panel.registerBeforeLeave!(guard, { checkpoint: true })
      await fire(view.find('input')!, 'onUpdate:value', 'draft')
      const change = { group: 'run', field: 'name', value: 'new' }
      const saving = panel.saveConfig([change], 'commit')
      await vi.waitFor(() => expect(commit).toHaveBeenCalledOnce())
      expect(commit.mock.calls[0][0].data).toMatchObject({ data: { run: { name: 'new' } } })
      pressSaveShortcut()
      expect(await panel.saveConfig([{ ...change, value: 'late' }], 'draft')).toMatchObject({
        ok: false,
        code: 'read_only',
      })
      expect(guard).not.toHaveBeenCalled()
      expect(write).not.toHaveBeenCalled()
      request.resolve({ status: 200, data: { code: 200 } })
      expect((await saving).ok).toBe(true)
      await vi.waitFor(() =>
        expect(write).toHaveBeenCalledExactlyOnceWith({
          scriptId: 's',
          data: { info: { name: 'draft' } },
        })
      )
      expect(guard).toHaveBeenCalledOnce()
    } finally {
      request.resolve({ status: 200, data: { code: 200 } })
    }
  })

  it('离页等待期间显式提交失败，保留表单且不自动再写一次', async () => {
    const request = deferred<{ status: number; data: { code: number; message: string } }>()
    vi.spyOn(axios, 'request').mockReturnValueOnce(request.promise)
    const write = mockScriptWrite()
    const { view, panel } = await mountStageBlock()

    const saving = panel.saveConfig([{ group: 'run', field: 'name', value: 'new' }], 'commit')
    await nextTick()
    expect(view.all().some(node => node.props.inert === true)).toBe(true)
    expect(panel.busy.value).toBe(false)
    expect(view.find('button', 'core.plugins.save')).toBeUndefined()
    const closing = prepareAppClose()
    request.resolve({ status: 200, data: { code: 422, message: 'Invalid' } })
    expect((await saving).ok).toBe(false)
    await expect(closing).resolves.toBe(false)
    expect(write).not.toHaveBeenCalled()
    expect(message.error).not.toHaveBeenCalled()
    expect(panel.values.value.run.name).toBe('new')
  })

  it.each(['normalized', 'old'])('回读失败只重读，采用规范值 %s', async normalized => {
    const { read, state: response } = mockTaskScript({ items: 'old' })
    read.mockResolvedValueOnce(response).mockRejectedValueOnce(new Error('offline'))
    const release = deferred<ConfigUpdateOut>()
    const write = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockImplementationOnce(() => release.promise)
    const { view, panel } = await mountPanel()
    try {
      await panel.saveConfig([{ group: 'task', field: 'items', value: 'legacy' }], 'draft')
      await view.click('core.plugins.save')
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      const notification = refreshEditor()
      await nextTick()
      expect(read).toHaveBeenCalledOnce()
      release.resolve({ code: 200 })
      await notification
      await vi.waitFor(() => expect(view.text()).toContain('core.common.retry'))
      const latest = structuredClone(response)
      latest.data.s!.task!.items = normalized
      read.mockResolvedValueOnce(latest)
      await vi.waitFor(() =>
        expect(view.all().some(n => n.props['aria-busy'] === true)).toBe(false)
      )
      await view.click('core.common.retry')
      await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(3))
      await vi.waitFor(() => expect(panel.values.value.task?.items).toBe(normalized))
      expect(write).toHaveBeenCalledOnce()
      expect(read).toHaveBeenCalledTimes(3)
      expect(view.text()).not.toContain('core.plugins.save')
    } finally {
      release.resolve({ code: 200 })
    }
  })

  it('库存整表发生冲突时采用后台列表，保留其它编辑，下一次只提交基于新表的修改', async () => {
    const { read, state } = mockTaskScript({ items: '[1,2]', enabled: false })
    const write = mockScriptWrite()
    const { view, panel: raw } = await mountPanel()
    const panel = usePanel(raw, { checkpoint: true })
    await panel.saveConfig([{ group: 'task', field: 'items', value: '[1]' }], panel.editPhase)
    expect(read).toHaveBeenCalledOnce()
    const update = deferred<ScriptResponse>()
    read.mockImplementationOnce(() => update.promise)
    const refreshing = refreshEditor()
    await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    await nextTick()
    expect(panel.busy.value).toBe(false)
    await panel.saveConfig([{ group: 'task', field: 'enabled', value: true }], panel.editPhase)
    expect(panel.values.value.task?.enabled).toBe(true)
    expect(write).not.toHaveBeenCalled()
    state.data.s!.task!.items = '[1,2,3]'
    update.resolve(state)
    await refreshing
    await vi.waitFor(() =>
      expect(panel.values.value.task).toEqual({ items: '[1,2,3]', enabled: true })
    )
    expect(message.warning).toHaveBeenCalledOnce()
    await panel.saveConfig([{ group: 'task', field: 'items', value: '[1,3]' }], panel.editPhase)
    state.data.s!.task = { items: '[1,3]', enabled: true }
    await view.click('core.plugins.save')
    await vi.waitFor(() =>
      expect(write).toHaveBeenCalledExactlyOnceWith({
        scriptId: 's',
        data: { task: { items: '[1,3]', enabled: true } },
      })
    )
  })

  it('关窗等待插件保存并执行守卫，取消可销毁草稿确认，卸载后注销', async () => {
    const guard = vi.fn<() => boolean>().mockReturnValue(false)
    const panelMock = mockPanelComponent(panel => panel.registerBeforeLeave!(guard))
    mockBlockScript(stageMount)
    const writing = deferred<{ status: number; data: { code: number } }>()
    const pluginWrite = vi.spyOn(axios, 'request').mockReturnValueOnce(writing.promise)
    const explicitWrite = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValueOnce({ code: 422, message: 'Invalid' })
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
      expect(explicitWrite).toHaveBeenCalledOnce()
      await view.click('core.plugins.save')
      await vi.waitFor(() => expect(explicitWrite).toHaveBeenCalledTimes(2))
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

  it('同面板 3 个挂起守卫与多插件区块共用 10 秒总预算，超时阻止关窗', async () => {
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
      await expect(closing).resolves.toBe(false)
      expect(message.error).toHaveBeenCalledExactlyOnceWith('core.plugins.editorGuardTimeout')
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
      await view.click('core.plugins.save')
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
      expect(view.find('button', 'core.plugins.save')).toBeDefined()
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
      const body = request.data as { data: SettingsValues }
      if (body.data.Second?.run === true)
        return { status: 200, data: { code: 200, triggerTasks: { 'Second.run': 'job' } } }
      if (fail)
        return {
          status: 200,
          data: { code: 422, message: 'Invalid count', fieldErrors: { 'Second.Count': 'invalid' } },
        }
      Object.assign(config.data.p.First, body.data.First)
      Object.assign(config.data.p.Second, body.data.Second)
      read.mockResolvedValue(structuredClone(config))
      return { status: 200, data: { code: 200 } }
    })
    const actionState = vi
      .spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost')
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
      expect(await panel.runAction('Second', 'run')).toBe('cancelled')
      expect(writes[2]).toEqual({
        path: '/api/plan/update',
        body: { planId: 'p', data: { First: { Count: 4 }, Second: { Count: 6 } } },
      })
      fail = false
      expect(await panel.runAction('Second', 'run')).toBe('success')
      expect(writes[3]).toEqual(writes[2])
      actionState.mockResolvedValue({ code: 200, data: { state: BackgroundTaskState.CANCELLED } })
      expect(await panel.runAction('Second', 'run')).toBe('cancelled')
      expect(writes.slice(4)).toEqual(
        Array.from({ length: 2 }, () => ({
          path: '/api/plan/update',
          body: { planId: 'p', data: { Second: { run: true } } },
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
  it('联动选项修正后，手动保存一次提交全部依赖字段', async () => {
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
      expect(write).not.toHaveBeenCalled()
      await view.click('core.plugins.save')
      await vi.waitFor(() => expect(write).toHaveBeenCalledOnce())
      await vi.waitFor(() => expect(view.find('input')!.props.disabled).toBe(false))
      expect(write.mock.calls).toEqual([
        [{ scriptId: 's', data: { Setup: { Region: 'jp', Profile: 'jp-profile' } } }],
      ])
    } finally {
      view.app.unmount()
    }
  })
  it('行内动作使用本配置的可见触发器，放弃路径草稿后回读并保留其他修改', async () => {
    const hints = {
      info: [
        { field: 'path', component: 'path', action_ref: 'info.Discover' },
        { field: 'name' },
        { field: 'Discover', component: 'button', editable: true },
      ],
    }
    const read = vi
      .spyOn(Service, 'getScriptApiScriptsGetPost')
      .mockResolvedValue(detail('s', { info: { path: 'old', name: 'one' } }, hints))
    const command = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValue({ code: 200, triggerTasks: { 'info.Discover': 'job' } })
    vi.spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost').mockResolvedValue({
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
      await fire(input('one'), 'onUpdate:value', 'unsaved')
      await view.click('Discover')
      await vi.waitFor(() => expect(confirm).toHaveBeenCalledOnce())
      expect(command).not.toHaveBeenCalled()
      expect(input('draft')).toBeDefined()
      read.mockResolvedValue(detail('s', { info: { path: 'discovered', name: 'one' } }, hints))
      await view.click('Discover')
      await vi.waitFor(() => expect(input('discovered')).toBeDefined())
      expect(command).toHaveBeenCalledWith({
        scriptId: 's',
        data: { info: { Discover: true } },
      })
      expect(input('unsaved')).toBeDefined()
      read.mockResolvedValue(
        detail(
          's',
          { info: { path: 'discovered', name: 'one' } },
          {
            info: hints.info.map(hint =>
              hint.field === 'Discover'
                ? { ...hint, state: TriggerUiState.BUSY, editable: false }
                : hint
            ),
          }
        )
      )
      await client.refetchQueries({ queryKey: ['declarative-config'] })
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
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValue({ code: 200, triggerTasks: { 'action.import_native': 'job' } })
    vi.spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost').mockResolvedValue({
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
        scriptId: 's',
        data: { action: { import_native: true } },
      })
      expect(message.success).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
    }
  })
  it('托管进入和保存后归档，恢复期间拦截保存和离页，成功后替换草稿', async () => {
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
    const restoring = deferred<ConfigBackupRestoreOut>()
    const restore = vi
      .spyOn(Service, 'restoreConfigBackupApiApiScriptsBackupRestorePost')
      .mockResolvedValueOnce({ code: 409, target: 'run' })
      .mockReturnValueOnce(restoring.promise)
    const write = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValue({ code: 200 })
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
      await view.click('core.plugins.save')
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
      const pending = confirm.mock.lastCall![0].onOk!()
      window.dispatchEvent(Object.assign(new Event('keydown'), { key: 's', ctrlKey: true }))
      await expect(prepareAppClose()).resolves.toBe(false)
      await view.router.push('/scripts')
      expect(view.router.currentRoute.value.path).toBe(scriptPath)
      expect(write).toHaveBeenCalledOnce()
      restoring.resolve({ code: 200, target: 'run' })
      await pending
      expect(restore).toHaveBeenLastCalledWith({
        scriptId: 's',
        userId: null,
        target: 'run',
        time,
        force: true,
      })
      await vi.waitFor(() => expect(view.find('input')!.props.value).toBe(6))
      expect(message.warning).not.toHaveBeenCalled()
      expect(view.find('button', 'core.plugins.save')).toBeUndefined()
      await expect(prepareAppClose()).resolves.toBe(true)
      expect(write).toHaveBeenCalledOnce()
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

  it.each([
    ['账号', userPath, '/scripts/s/users/v/edit/plugin/Demo15', 'core.edit.accountScriptConfig'],
    ['托管', scriptPath, '/scripts/t/edit/plugin/Demo15', 'core.edit.openConfigWindow'],
  ])('切换%s后可立即打开配置，迟到的启动响应只关闭旧任务', async (_, from, to, launch) => {
    const user = from === userPath
    const read = user
      ? vi.spyOn(Service, 'getUserApiScriptsUserGetPost')
      : vi.spyOn(Service, 'getScriptApiScriptsGetPost')
    read.mockResolvedValueOnce(nativeDetail(user ? 'u' : 's', 'config'))
    read.mockResolvedValue(nativeDetail(user ? 'v' : 't', 'config'))
    const late = deferred<TaskCreateOut>()
    const start = mockNativeTask('new-session').mockReturnValueOnce(late.promise)
    const stop = vi.spyOn(taskApi, 'stopNativeConfig').mockResolvedValue({ code: 200 })
    const view = await editorView(from, client)
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('button', launch)).toBeDefined())
      vi.useFakeTimers()
      const opening = view.click(launch)
      await vi.advanceTimersByTimeAsync(1500)
      expect(start).toHaveBeenCalledOnce()
      const navigation = view.router.push(to)
      await vi.advanceTimersByTimeAsync(8500)
      await Promise.all([opening, navigation])
      expect(view.router.currentRoute.value.path).toBe(to)
      await view.click(launch)
      await vi.waitFor(() => expect(start).toHaveBeenCalledTimes(2))
      expect(start).toHaveBeenLastCalledWith({
        mode: TaskMode.SCRIPT_CONFIG,
        tasks: { 0: { uid: user ? 's' : 't', children: { 0: { uid: user ? 'v' : 'default' } } } },
      })
      await vi.waitFor(() =>
        expect(view.find('button', 'core.scripts.mask.saveConfig')).toBeDefined()
      )
      late.resolve({ code: 200, taskId: 'old-session' })
      await vi.waitFor(() =>
        expect(stop).toHaveBeenCalledExactlyOnceWith('old-session', 'close', expect.any(Number))
      )
      expect(view.find('button', 'core.scripts.mask.saveConfig')).toBeDefined()
    } finally {
      view.app.unmount()
      vi.useRealTimers()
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

  it('恢复前守卫可以拒绝，放行时不提交即将被替换的草稿', async () => {
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(
      detail('s', { info: { name: 'saved' } }, { info: [{ field: 'name', editable: true }] })
    )
    const restore = vi
      .spyOn(Service, 'restoreConfigBackupApiApiScriptsBackupRestorePost')
      .mockResolvedValue({ code: 200, target: 'run' })
    const write = vi.spyOn(Service, 'updateScriptApiScriptsUpdatePost')
    const { editor } = await render(scriptPath)
    const panel = editor.wheelEditor(false)
    const guard = vi.fn().mockResolvedValueOnce(false).mockResolvedValue(true)
    panel.registerBeforeLeave!(guard)
    editor.draft.update('info', 'name', 'pending')
    await editor.restoreApi.restore('run', 't')
    expect(restore).not.toHaveBeenCalled()
    expect(editor.draft.values.info.name).toBe('pending')
    await editor.restoreApi.restore('run', 't')
    expect(guard).toHaveBeenCalledTimes(2)
    expect(restore).toHaveBeenCalledOnce()
    expect(write).not.toHaveBeenCalled()
    expect(editor.draft.values.info.name).toBe('saved')
  })

  it('计划切换模式时确认放弃失败草稿，同一编辑器再次离页不重提', async () => {
    vi.spyOn(Service, 'getPlanApiPlanGetPost').mockResolvedValue(
      detail('p', { all: { stage: '-' } }, { all: [{ field: 'stage', editable: true }] })
    )
    const write = vi
      .spyOn(Service, 'updatePlanApiPlanUpdatePost')
      .mockResolvedValueOnce({ code: 422, message: 'Invalid stage' })
      .mockResolvedValue({ code: 200 })
    const confirm = vi.fn<() => Promise<boolean>>().mockResolvedValue(true)
    vi.spyOn(confirmation, 'useConfirm').mockReturnValue({ confirm, alert: vi.fn() })
    const { editor } = await render('/plan')
    editor.draft.update('all', 'stage', '1-7')
    expect(await editor.beforeLeave()).toBe(true)
    expect(confirm).toHaveBeenCalledOnce()
    expect(editor.draft.values.all.stage).toBe('-')
    expect(await editor.beforeLeave()).toBe(true)
    expect(write).toHaveBeenCalledOnce()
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
