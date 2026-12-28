// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, type Component } from 'vue'
import { deferred, fire, testView } from '../../../tests/vueRenderer'
import QueueView from './index.vue'

const api = vi.hoisted(() => ({
  getQueues: vi.fn(),
  createQueue: vi.fn(),
  reorderQueues: vi.fn(),
}))
const audio = vi.hoisted(() => ({ playSound: vi.fn() }))
const messages = vi.hoisted(() => ({
  error: vi.fn(),
  info: vi.fn(),
  success: vi.fn(),
  warning: vi.fn(),
}))

vi.mock('@/services/configUiSync', () => ({
  useConfigLoader:
    (_key: unknown, load: (read: (snapshot: Record<string, unknown>) => void) => unknown) =>
    async () =>
      load(() => {}),
}))
vi.mock('@/composables/useQueueApi', () => ({
  queueApi: {
    getQueues: api.getQueues,
    createQueue: api.createQueue,
    reorderQueues: api.reorderQueues,
    updateQueue: vi.fn(),
  },
}))
vi.mock('@/composables/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ playSound: audio.playSound }),
}))
vi.mock('ant-design-vue', () => ({ message: messages }))
vi.mock('@ant-design/icons-vue', () => ({
  PlusOutlined: { render: () => null },
  EditOutlined: { render: () => null },
}))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))
vi.mock('@/components/ui', () => ({
  PageHeader: defineComponent({
    setup:
      (_, { slots }) =>
      () =>
        h('header', slots.actions?.()),
  }),
  SectionCard: defineComponent({
    setup:
      (_, { slots }) =>
      () =>
        h('section', [slots.title?.(), slots.default?.()]),
  }),
}))
vi.mock('./components/QueueDeleteButton.vue', () => ({
  default: defineComponent({ setup: () => () => null }),
}))
vi.mock('./components/QueueTriggerSettings.vue', () => ({
  default: defineComponent({ setup: () => () => null }),
}))
vi.mock('./components/QueueCycleSettings.vue', () => ({
  default: defineComponent({ setup: () => () => null }),
}))
vi.mock('@/views/queue/components/QueueItemManager.vue', () => ({
  default: defineComponent({ setup: () => () => null }),
}))
vi.mock('@/views/queue/components/TimeSetManager.vue', () => ({
  default: defineComponent({ setup: () => () => null }),
}))
vi.mock('@/components/ExtraScriptSection.vue', () => ({
  default: defineComponent({ setup: () => () => null }),
}))
vi.mock('./useQueueTimeSets', async () => {
  const { ref } = await import('vue')
  return {
    useQueueTimeSets: () => ({
      timeSetList: {
        ownerQueueId: ref(''),
        locked: ref(false),
        dimmed: ref(false),
        select: vi.fn(),
        fail: vi.fn(),
        forget: vi.fn(),
      },
      currentTimeSets: ref([]),
      refreshTimeSets: vi.fn().mockResolvedValue(undefined),
      onTimeSetSaved: vi.fn(),
    }),
  }
})
vi.mock('./useQueueItems', async () => {
  const { ref } = await import('vue')
  return {
    useQueueItems: () => ({
      queueItemList: {
        ownerQueueId: ref(''),
        locked: ref(false),
        dimmed: ref(false),
        select: vi.fn(),
        fail: vi.fn(),
        forget: vi.fn(),
      },
      currentQueueItems: ref([]),
      refreshQueueItems: vi.fn().mockResolvedValue(undefined),
      onQueueItemSaved: vi.fn(),
    }),
  }
})
vi.mock('vuedraggable', () => ({
  default: defineComponent({
    props: ['modelValue'],
    emits: ['update:modelValue'],
    setup(props, { emit, slots }) {
      return () =>
        h(
          'drag',
          {
            order: props.modelValue.map((queue: { id: string }) => queue.id).join(','),
            onReorder: (ids: string[]) => {
              const byId = new Map(
                props.modelValue.map((queue: { id: string }) => [queue.id, queue])
              )
              emit(
                'update:modelValue',
                ids.map(id => byId.get(id))
              )
            },
          },
          props.modelValue.map((element: { id: string }) => slots.item?.({ element }))
        )
    },
  }),
}))

const snapshot = (names: Record<string, string>) => ({
  code: 200,
  index: Object.keys(names).map(uid => ({ uid, type: 'QueueConfig' })),
  data: Object.fromEntries(
    Object.entries(names).map(([uid, name]) => [uid, { Info: { Name: name } }])
  ),
})
const flush = async () => {
  for (let i = 0; i < 8; i++) await nextTick()
}

it('新增与排序失败回读交错时新队列只插入一次且仍能拖动排序', async () => {
  vi.stubGlobal('window', {
    electronAPI: { getLogger: () => ({ debug: vi.fn(), error: vi.fn() }) },
  })
  const initial = snapshot({ A: 'A', B: 'B' })
  const withNewQueue = snapshot({ A: 'A', B: 'B', C: 'C' })
  api.getQueues.mockResolvedValueOnce(initial).mockResolvedValue(withNewQueue)
  api.createQueue.mockResolvedValue({ code: 200, queueId: 'C' })
  const playSound = deferred<void>()
  audio.playSound.mockReturnValue(playSound.promise)

  const view = testView(QueueView as Component)
  view.stub({
    ASpin: 'spin',
    AButton: 'button',
    ASpace: 'space',
    ATag: 'tag',
    AInput: 'input',
    AForm: 'form',
    NoData: 'nodata',
  })
  try {
    view.mount()
    await flush()
    expect(view.find('drag')!.props.order).toBe('A,B')

    // 点新增：后端已经创建 C，但新增回调还停在等待提示音
    const addButton = view.find('button', 'core.queue.create')!
    await fire(addButton, 'onClick')
    await vi.waitFor(() => expect(audio.playSound).toHaveBeenCalledWith('add_queue'))

    // 这时马上拖动 A/B：只带 A/B 的顺序被后端以集合不完整拒绝，触发失败回读
    api.reorderQueues.mockResolvedValueOnce({
      code: 500,
      status: 'error',
      message: '顺序列表必须与现有成员一致，且无重复',
    })
    await fire(view.find('drag')!, 'onReorder', ['B', 'A'])
    await flush()
    expect(api.reorderQueues).toHaveBeenCalledWith({ indexList: ['B', 'A'] })
    expect(view.find('drag')!.props.order).toBe('A,B,C')

    // 失败回读完成后新增回调才继续：C 不能再被插入一次
    playSound.resolve()
    await flush()
    expect(view.find('drag')!.props.order).toBe('A,B,C')

    // 队列列表仍可继续拖动排序
    api.reorderQueues.mockResolvedValueOnce({ code: 200, status: 'ok' })
    await fire(view.find('drag')!, 'onReorder', ['C', 'A', 'B'])
    await flush()
    expect(api.reorderQueues).toHaveBeenLastCalledWith({ indexList: ['C', 'A', 'B'] })
    expect(view.find('drag')!.props.order).toBe('C,A,B')
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
