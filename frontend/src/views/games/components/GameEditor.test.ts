// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, shallowRef, type Slots } from 'vue'
import { createI18n } from 'vue-i18n'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { deferred, fire, testView } from '../../../../tests/vueRenderer'
import { TriggerUiState, type GameTypeItem } from '@/api'
import type { GameDeviceRow, GameRow } from '@/types/games'
import CreateInstance from './CreateInstance.vue'
import DeviceSettings from './DeviceSettings.vue'
import GameEditor from './GameEditor.vue'

const update = vi.fn()
const create = vi.fn()
const searchPaths = vi.fn()
const updateDevice = vi.fn()
const run = vi.fn()
vi.mock('@/composables/useGameTriggers', () => ({
  useGameTriggers: () => ({ run }),
}))
vi.mock('@/composables/useGamesApi', () => ({
  useGamesApi: () => ({ update, create, updateDevice, searchPaths }),
}))
vi.mock('ant-design-vue', async importOriginal => ({
  ...(await importOriginal<typeof import('ant-design-vue')>()),
  message: { info: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))
vi.mock('@/utils/environment', async importOriginal => ({
  ...(await importOriginal<typeof import('@/utils/environment')>()),
  isBrowserDevelopment: () => false,
}))
vi.mock('@/components/DocLink.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/ui/AppModal.vue', () => ({
  default: {
    setup:
      (_props: unknown, { slots }: { slots: Slots }) =>
      () =>
        h('modal', slots.default?.()),
  },
}))

function mountEditor(view: ReturnType<typeof testView>) {
  view.stub({
    ASpace: 'div',
    ASpaceCompact: 'div',
    ASteps: 'div',
    AFlex: 'div',
    AInputPassword: 'input',
    AInputNumber: 'input',
    ADatePicker: 'input',
    ATimePicker: 'input',
    ASegmented: 'div',
    ASpin: 'div',
    AButton: 'button',
    AInput: 'input',
    ASelect: 'select',
    ATextarea: 'textarea',
    ATooltip: 'span',
  })
  view.app.use(VueQueryPlugin, { queryClient: new QueryClient() }).use(
    createI18n({
      legacy: false,
      locale: 'en',
      missingWarn: false,
      fallbackWarn: false,
    })
  )
  view.mount()
}

it('新建实例只提交当前可编辑字段，清空旧名称并保留插件选项的原始类型', async () => {
  const game: GameRow = {
    uid: 'game',
    type: {
      type: 'demo',
      name: 'Demo',
      pluginName: 'demo',
      configType: 'Demo',
      kind: 'emulator',
      defaults: {},
      hints: [],
    },
    document: {
      creation: { name: '旧名称', preset: 1, locked: 3, hidden: 4 },
      ui: {
        hints: {
          action: [{ field: 'create_instance', editable: true, state: TriggerUiState.IDLE }],
          creation: [
            { field: 'name', component: 'input', editable: true },
            {
              field: 'preset',
              component: 'select',
              editable: true,
              options: [{ value: 1 }, { value: 2 }],
            },
            { field: 'locked', component: 'input', editable: false },
            {
              field: 'hidden',
              component: 'input',
              editable: true,
              show_when: { 'creation.preset': [1] },
            },
          ],
        },
      },
    },
  }
  const view = testView(defineComponent(() => () => h(CreateInstance, { open: true, game })))
  mountEditor(view)
  try {
    expect(view.find('input')?.props.value).toBe('')
    expect(view.find('select')?.props.value).toBe(1)
    await fire(view.find('input')!, 'onUpdate:value', '新实例')
    await fire(view.find('select')!, 'onUpdate:value', 2)
    await fire(view.find('modal')!, 'onOk')
    expect(update).toHaveBeenCalledWith(game, { creation: { name: '新实例', preset: 2 } })
    expect(run).toHaveBeenCalledWith(game, game.uid, 'create_instance')
  } finally {
    view.app.unmount()
  }
})

it('扩展组单独保存，不附带游戏信息或其他组的字段', async () => {
  const row = {
    uid: 'game',
    type: {
      type: 'demo',
      name: 'Demo',
      pluginName: 'demo',
      configType: 'Game',
      kind: 'emulator',
      defaults: {},
      hints: [],
    },
    document: {
      info: { name: '宿主名称' },
      extra: { value: '原值' },
      ui: {
        hints: {
          extra: [{ field: 'value', component: 'input', editable: true }],
          action: [{ field: 'save', editable: true }],
        },
      },
    },
  }
  const view = testView(
    defineComponent(() => () => h(GameEditor, { open: true, group: 'extra', row, types: [] }))
  )
  mountEditor(view)
  try {
    await fire(view.find('header')!, 'onClick')
    expect(view.find('input')?.props.value).toBe('原值')
    await fire(view.find('input')!, 'onUpdate:value', '新值')
    await fire(view.find('button', 'core.emulator2.save')!, 'onClick')
    expect(update).toHaveBeenLastCalledWith(row, { extra: { value: '新值' } })
  } finally {
    view.app.unmount()
  }
})

it('同一目标回读保留展开状态和未保存的编辑，切换目标才重置', async () => {
  const row = shallowRef<GameRow>({
    uid: 'first',
    type: {
      type: 'mumu',
      name: 'MuMu',
      configType: 'MuMuGame',
      kind: 'emulator',
      pluginName: 'mumu_adapter',
      defaults: {},
      hints: [],
    },
    document: {
      info: { name: '原名称' },
      ui: {
        hints: {
          info: [{ field: 'name', component: 'input', editable: true, span: 16 }],
          action: [{ field: 'save', editable: true }],
        },
      },
    },
  })
  const view = testView(
    defineComponent(() => () => h(GameEditor, { open: true, row: row.value, types: [] }))
  )
  mountEditor(view)
  try {
    await fire(view.find('header')!, 'onClick')
    await fire(view.find('input')!, 'onUpdate:value', '未保存的名称')
    const idle = row.value
    row.value = {
      ...idle,
      document: {
        ...idle.document,
        ui: {
          hints: {
            info: idle.document.ui!.hints!.info!,
            action: [
              { field: 'refresh', state: TriggerUiState.BUSY, editable: false },
              { field: 'save', editable: false },
            ],
          },
        },
      },
    }
    await nextTick()
    expect(view.find('input')?.props.disabled).toBe(false)
    expect(view.find('button', 'core.emulator2.save')?.props.disabled).toBe(true)
    row.value = { ...idle, document: { ...idle.document, info: { name: '回读名称' } } }
    await nextTick()
    expect(view.find('input')?.props.value).toBe('未保存的名称')
    expect(view.all().find(node => node.props['aria-label'] === 'name')?.props.style).toMatchObject(
      {
        '--config-field-span': 16,
      }
    )
    await fire(view.find('button', 'core.emulator2.save')!, 'onClick')
    expect(update).toHaveBeenCalledWith(row.value, { info: { name: '未保存的名称' } })

    row.value = { ...row.value, uid: 'second' }
    await nextTick()
    expect(view.find('input')).toBeUndefined()
    await fire(view.find('header')!, 'onClick')
    expect(view.find('input')?.props.value).toBe('回读名称')
  } finally {
    view.app.unmount()
  }
})

it('新建切换适配器后只提交当前声明的可编辑字段，多值文本逐行还原', async () => {
  const types: GameRow['type'][] = [
    {
      type: 'first',
      configType: 'First',
      kind: 'emulator',
      name: 'First',
      pluginName: 'a',
      defaults: { name: '默认名称' },
      hints: [{ field: 'name', component: 'input', editable: true }],
    },
    {
      type: 'second',
      configType: 'Second',
      kind: 'client',
      name: 'Second',
      pluginName: 'b',
      defaults: { name: '新名称', lines: ['a b'], locked: '只读', hidden: '隐藏', active: false },
      hints: [
        { field: 'name', component: 'input', editable: true },
        { field: 'lines', component: 'textarea', multiple: true, editable: true },
        { field: 'locked', component: 'input', editable: false },
        {
          field: 'hidden',
          component: 'input',
          editable: true,
          show_when: { 'info.active': [true] },
        },
      ],
    },
  ]
  create.mockResolvedValue({ order: [] })
  const view = testView(defineComponent(() => () => h(GameEditor, { open: true, types })))
  mountEditor(view)
  try {
    expect(view.find('input')?.props.value).toBe('默认名称')
    await fire(view.find('input')!, 'onUpdate:value', '旧草稿')
    await fire(view.find('select')!, 'onUpdate:value', 'second')
    expect(view.find('input')?.props.value).toBe('新名称')
    expect(view.find('textarea')?.props.value).toBe('a b')
    expect(view.all().filter(node => node.tag === 'input')).toHaveLength(2)
    await fire(view.find('textarea')!, 'onUpdate:value', 'a b\n\nc')
    await fire(view.find('modal')!, 'onOk')
    expect(create).toHaveBeenCalledWith({
      type: 'second',
      data: { info: { name: '新名称', lines: ['a b', 'c'] } },
    })
  } finally {
    view.app.unmount()
  }
})

it('连接表单保留回读期间的草稿，保存时只提交最新声明仍允许编辑的字段', async () => {
  const device = shallowRef<GameDeviceRow>({
    uid: 'device',
    document: {
      info: {
        name: '设备',
        adb_address: 'old',
        flags: ['with space', 'second'],
      } as GameDeviceRow['document']['info'],
      ui: {
        hints: {
          info: [
            { field: 'name', component: 'input', editable: false },
            { field: 'adb_address', component: 'input', editable: true },
            { field: 'flags', component: 'input', multiple: true, editable: true },
          ],
          action: [{ field: 'connection', editable: true }],
        },
      },
    },
  })
  const game = (): GameRow => ({
    uid: 'game',
    type: {
      type: 'demo',
      pluginName: 'demo',
      configType: 'Demo',
      kind: 'emulator',
      name: 'Demo',
      defaults: {},
      hints: [],
    },
    document: { devices: { data: { device: device.value.document } } },
  })
  const view = testView(
    defineComponent(
      () => () =>
        h(DeviceSettings, {
          open: true,
          game: game(),
          device: device.value,
          kind: 'connection',
        })
    )
  )
  mountEditor(view)
  try {
    expect(view.find('textarea')?.props.value).toBe('with space\nsecond')
    expect(view.all().filter(node => node.tag === 'input')).toHaveLength(1)
    await fire(view.find('input')!, 'onUpdate:value', ' new ')
    await fire(view.find('textarea')!, 'onUpdate:value', 'draft')
    const { info, action } = device.value.document.ui!.hints!
    device.value = {
      ...device.value,
      document: { ...device.value.document, ui: { hints: { action, info: info!.slice(0, 2) } } },
    }
    await nextTick()
    expect(view.find('textarea')).toBeUndefined()
    expect(view.find('input')?.props.value).toBe(' new ')
    await fire(view.find('modal')!, 'onOk')
    expect(updateDevice).toHaveBeenCalledWith(game(), 'device', { info: { adb_address: 'new' } })
  } finally {
    view.app.unmount()
  }
})

it('新建模拟器只在点击后查找路径，选择后仍需确认保存', async () => {
  create.mockReset().mockResolvedValue({ order: [{ uid: 'created' }] })
  searchPaths.mockReset()
  const types: GameTypeItem[] = ['mumu', 'ldplayer', 'avd', 'general_emulator'].map(type => ({
    type,
    name: type,
    configType: type,
    kind: 'emulator',
    pluginName: type,
    defaults: { path: null },
    hints: [{ field: 'path', component: 'path', editable: true, span: 24 }],
  }))
  const view = testView(defineComponent(() => () => h(GameEditor, { open: true, types })))
  mountEditor(view)
  const clickSearch = () => fire(view.find('button', 'core.games.autoFindPath')!, 'onClick')
  const path = () => view.find('input')
  const multi = () =>
    view
      .all()
      .find(node => node.tag === 'select' && node.props['aria-label'] === 'core.games.selectDiscoveredPath')
  try {
    expect(searchPaths).not.toHaveBeenCalled()
    expect(view.find('button', 'core.comp.pickFile')).toBeTruthy()
    const stale = deferred<{ data: string[] }>()
    searchPaths.mockReturnValueOnce(stale.promise)
    await clickSearch()
    const signal = searchPaths.mock.calls[0]?.[1] as AbortSignal
    expect(searchPaths).toHaveBeenLastCalledWith('mumu', signal)
    await fire(view.find('select')!, 'onUpdate:value', 'ldplayer')
    expect(signal.aborted).toBe(true)
    stale.resolve({ data: ['D:/mumu.exe'] })
    await nextTick()
    expect(path()?.props.value ?? '').toBe('')

    searchPaths.mockResolvedValueOnce({ data: ['D:/ldconsole.exe'] })
    await clickSearch()
    await vi.waitFor(() => expect(path()?.props.value).toBe('D:/ldconsole.exe'))
    searchPaths.mockResolvedValueOnce({ data: [] })
    await clickSearch()
    expect(path()?.props.value).toBe('D:/ldconsole.exe')
    searchPaths.mockRejectedValueOnce(new Error('lookup unavailable'))
    await clickSearch()
    expect(path()?.props.value).toBe('D:/ldconsole.exe')

    await fire(view.find('select')!, 'onUpdate:value', 'avd')
    searchPaths.mockResolvedValueOnce({ data: ['D:/modavd', 'E:/modavd'] })
    await clickSearch()
    await vi.waitFor(() => expect(multi()).toBeDefined())
    expect(path()?.props.value ?? '').toBe('')
    await fire(multi()!, 'onUpdate:value', 'E:/modavd')
    expect(path()?.props.value).toBe('E:/modavd')
    expect(create).not.toHaveBeenCalled()
    await fire(view.find('modal')!, 'onOk')
    expect(create).toHaveBeenCalledExactlyOnceWith({
      type: 'avd',
      data: { info: { path: 'E:/modavd' } },
    })
    await fire(view.find('select')!, 'onUpdate:value', 'general_emulator')
    expect(view.find('button', 'core.games.autoFindPath')).toBeUndefined()
  } finally {
    view.app.unmount()
  }
})
