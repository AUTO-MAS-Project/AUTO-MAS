// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick } from 'vue'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { queryClient } from '@/services/queryClient'
import { deferred, fire, testView } from '../../../tests/vueRenderer'

const { api, message, playSound } = vi.hoisted(() => ({
  api: { getQueues: vi.fn(), deleteQueue: vi.fn(), getItems: vi.fn() },
  message: { warning: vi.fn(), success: vi.fn(), error: vi.fn() },
  playSound: vi.fn(),
}))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/services/websocket/connection', () => ({}))
vi.mock('@/services/websocket/subscriptions', () => ({}))
vi.mock('@/composables/useAudioPlayer', () => ({ useAudioPlayer: () => ({ playSound }) }))
vi.mock('@/api', () => ({
  Service: {
    deleteQueueApiQueueDeletePost: api.deleteQueue,
    getQueuesApiQueueGetPost: api.getQueues,
    getTimeSetApiQueueTimeGetPost: api.getItems,
    getItemApiQueueItemGetPost: api.getItems,
  },
}))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message }))
vi.mock('@ant-design/icons-vue', () => ({
  EditOutlined: () => null,
  PlusOutlined: () => null,
  DeleteOutlined: () => null,
}))
vi.mock('@/components/ui', () => ({
  PageHeader: defineComponent(
    (_, { slots }) =>
      () =>
        h('header', slots.actions?.())
  ),
  SectionCard: defineComponent(
    (_, { slots }) =>
      () =>
        h('section', [slots.title?.(), slots.default?.()])
  ),
  ConfirmActionButton: { render: () => h('delete') },
}))
vi.mock('./components/QueueItemManager.vue', () => ({ default: () => null }))
vi.mock('./components/QueueCycleSettings.vue', () => ({ default: { render: () => h('cycle') } }))
vi.mock('./components/QueueTriggerSettings.vue', () => ({
  default: { render: () => h('trigger') },
}))
vi.mock('./components/TimeSetManager.vue', () => ({ default: () => null }))
vi.mock('@/components/ExtraScriptSection.vue', () => ({ default: () => null }))

afterEach(() => {
  queryClient.clear()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

async function mountQueues(withCachedC = true) {
  vi.stubGlobal('window', {
    electronAPI: { getLogger: () => ({ debug: vi.fn(), error: vi.fn() }) },
  })
  api.getItems.mockResolvedValue({ code: 200, index: [], data: {} })
  const queues = ['A', 'B', 'C']
  api.getQueues.mockImplementation(async () => ({
    code: 200,
    index: queues.map(uid => ({ uid })),
    data: Object.fromEntries(
      queues
        .filter(id => id !== 'C' || withCachedC)
        .map(id => [
          id,
          {
            Info: { Name: id, TimeEnabled: id === 'C', CycleEnabled: id === 'C' },
            Cycle: { IntervalMinutes: 45 },
          },
        ])
    ),
  }))
  const { default: QueueManager } = await import('./index.vue')
  const view = testView(QueueManager)
  view.stub({
    AButton: 'button',
    ASpace: 'span',
    ATag: 'span',
    ASpin: 'spin',
    AForm: 'form',
    AInput: 'input',
  })
  view.app.component(
    'NoData',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('empty', slots.description?.())
    )
  )
  view.app.use(VueQueryPlugin, { queryClient })
  view.mount()
  await vi.waitFor(() => expect(view.find('button', 'A')?.props.type).toBe('primary'))
  const remove = () => (view.find('delete')!.props.confirm as () => Promise<void>)()
  return { view, remove, queues }
}

it('keeps a queue on save failure and clears a stale selection without reporting success', async () => {
  const { view, remove, queues } = await mountQueues()
  try {
    api.deleteQueue.mockResolvedValueOnce({ code: 500, message: 'save failed' })
    await remove()
    expect(message.error).toHaveBeenCalledOnce()
    expect(view.find('button', 'A')?.props.type).toBe('primary')

    queues.shift()
    api.deleteQueue.mockResolvedValueOnce({ code: 404 })
    await remove()
    await nextTick()
    expect(view.find('button', 'A')?.props.type).toBeUndefined()
    expect(view.find('button', 'B')?.props.type).toBe('primary')
    expect(message.warning).toHaveBeenCalledWith('core.queue.toast.alreadyDeleted')
    expect(message.success).not.toHaveBeenCalled()
    expect(playSound).not.toHaveBeenCalled()

    queues.shift()
    api.deleteQueue.mockResolvedValueOnce({ code: 200 })
    await remove()
    expect(api.deleteQueue).toHaveBeenLastCalledWith({ queueId: 'B' })
    expect(view.find('button', 'C')?.props.type).toBe('primary')
    expect(message.success).toHaveBeenCalledOnce()
    expect(playSound).toHaveBeenCalledWith('delete_queue')
  } finally {
    view.app.unmount()
  }
})

it.each(['business', 'network'])(
  'keeps remaining queues when the 404 refresh fails (%s)',
  async failure => {
    const { view, remove, queues } = await mountQueues()
    try {
      queues.shift()
      api.deleteQueue.mockResolvedValueOnce({ code: 404 })
      if (failure === 'business')
        api.getQueues.mockResolvedValueOnce({ code: 500, message: 'failed' })
      else api.getQueues.mockRejectedValueOnce(new Error('offline'))
      await remove()
      await nextTick()
      expect(message.error).toHaveBeenCalledWith('core.scheduler.toast.loadQueueScriptsFailed')
      expect(view.find('empty')).toBeUndefined()
      expect(view.find('button', 'A')).toBeUndefined()
      expect(view.find('button', 'B')?.props.type).toBe('primary')
      expect(view.all().find(node => node.props.class === 'queue-title-text')?.text).toBe('B')
      if (failure === 'business')
        api.getQueues.mockResolvedValueOnce({ code: 500, message: 'failed', data: {} })
      else api.getQueues.mockRejectedValueOnce(new Error('offline'))
      await fire(view.find('button', 'C')!, 'onClick')
      await vi.waitFor(() =>
        expect(message.error).toHaveBeenCalledWith('core.queue.toast.loadQueueFailed')
      )
      expect(view.find('button', 'C')?.props.type).toBe('primary')
      expect(view.all().find(node => node.props.class === 'queue-title-text')?.text).toBe('C')
      expect(view.find('trigger')?.props.info).toMatchObject({
        Name: 'C',
        TimeEnabled: true,
        CycleEnabled: true,
      })
      expect(view.find('cycle')?.props.cycle).toEqual({ IntervalMinutes: 45 })
      expect(message.success).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
    }
  }
)

it.each(['switch', 'refresh', 'empty'])(
  'discards missing queues when the next full snapshot succeeds (%s)',
  async path => {
    const { view, remove, queues } = await mountQueues()
    try {
      queues.shift()
      api.deleteQueue.mockResolvedValueOnce({ code: 404 })
      api.getQueues.mockRejectedValueOnce(new Error('offline'))
      await remove()
      if (path === 'refresh') {
        await fire(view.find('button', 'C')!, 'onClick')
        await vi.waitFor(() =>
          expect(view.find('trigger')?.props.info).toMatchObject({ Name: 'C' })
        )
      }
      queues.pop()
      if (path === 'empty') queues.pop()
      if (path === 'refresh') await fire(view.find('trigger')!, 'onRefresh')
      else await fire(view.find('button', 'C')!, 'onClick')
      await vi.waitFor(() => expect(view.find('button', 'C')).toBeUndefined())
      if (path === 'empty') {
        expect(view.find('empty')).toBeDefined()
        expect(view.find('trigger')).toBeUndefined()
        expect(view.find('delete')).toBeUndefined()
        expect(view.find('button', 'core.common.retry')).toBeUndefined()
      } else {
        expect(view.find('button', 'B')?.props.type).toBe('primary')
        expect(view.all().find(node => node.props.class === 'queue-title-text')?.text).toBe('B')
        expect(view.find('trigger')?.props.info).toMatchObject({ Name: 'B', TimeEnabled: false })
        expect(view.find('cycle')).toBeUndefined()
      }
    } finally {
      view.app.unmount()
    }
  }
)

it('hides the previous editor and retries the selected queue when no detail is cached', async () => {
  const { view, remove, queues } = await mountQueues(false)
  try {
    queues.shift()
    api.deleteQueue.mockResolvedValueOnce({ code: 404 })
    api.getQueues.mockRejectedValueOnce(new Error('offline'))
    await remove()
    api.getQueues.mockRejectedValueOnce(new Error('offline'))
    await fire(view.find('button', 'core.queue.newQueueName')!, 'onClick')
    await vi.waitFor(() => expect(view.find('button', 'core.common.retry')).toBeDefined())
    expect(view.find('button', 'B')).toBeDefined()
    expect(view.find('trigger')).toBeUndefined()
    expect(view.all().some(node => node.props.class === 'queue-edit-btn')).toBe(false)
    api.getQueues.mockResolvedValueOnce({
      code: 200,
      index: queues.map(uid => ({ uid })),
      data: { B: { Info: { Name: 'B' } }, C: { Info: { Name: 'C' } } },
    })
    await fire(view.find('button', 'core.common.retry')!, 'onClick')
    await vi.waitFor(() =>
      expect(view.all().find(node => node.props.class === 'queue-title-text')?.text).toBe('C')
    )
    expect(view.find('button', 'C')?.props.type).toBe('primary')
  } finally {
    view.app.unmount()
  }
})

it('offers a retry instead of an empty list if the last known queue disappears offline', async () => {
  const { view, remove, queues } = await mountQueues()
  try {
    api.deleteQueue.mockResolvedValue({ code: 404 })
    queues.splice(0, 2)
    await remove()
    queues.splice(0, 1, 'D')
    api.getQueues.mockRejectedValueOnce(new Error('offline'))
    await remove()
    await nextTick()
    expect(view.find('delete')).toBeUndefined()
    await fire(view.find('button', 'core.common.retry')!, 'onClick')
    await vi.waitFor(() => expect(view.find('button', 'D')?.props.type).toBe('primary'))
  } finally {
    view.app.unmount()
  }
})

it('preserves the new selection when a missing queue response arrives late', async () => {
  const { view, remove, queues } = await mountQueues()
  try {
    const request = deferred<{ code: number }>()
    api.deleteQueue.mockReturnValueOnce(request.promise)
    const pending = remove()
    await fire(view.find('button', 'C')!, 'onClick')
    queues.shift()
    request.resolve({ code: 404 })
    await pending
    await nextTick()
    expect(view.find('button', 'A')?.props.type).toBeUndefined()
    expect(view.find('button', 'C')?.props.type).toBe('primary')
  } finally {
    view.app.unmount()
  }
})

it('does not restore a deleted queue from an older switch response', async () => {
  const { view, remove } = await mountQueues()
  try {
    const deletion = deferred<{ code: number }>()
    const read = deferred<unknown>()
    api.deleteQueue.mockReturnValueOnce(deletion.promise)
    api.getQueues.mockReturnValueOnce(read.promise)
    const pending = remove()
    await fire(view.find('button', 'C')!, 'onClick')
    deletion.resolve({ code: 404 })
    await pending
    read.resolve({
      code: 200,
      index: ['A', 'B', 'C'].map(uid => ({ uid })),
      data: { A: { Info: { Name: 'A' } }, B: { Info: { Name: 'B' } }, C: { Info: { Name: 'C' } } },
    })
    await vi.waitFor(() => expect(api.getItems).toHaveBeenCalledWith({ queueId: 'C' }))
    expect(view.find('button', 'A')).toBeUndefined()
    expect(view.find('button', 'C')?.props.type).toBe('primary')
  } finally {
    view.app.unmount()
  }
})

it('only selects queues still on the server and clears the page when the last one is gone', async () => {
  const { view, remove, queues } = await mountQueues()
  try {
    api.deleteQueue.mockResolvedValue({ code: 404 })
    queues.splice(0, 2)
    await remove()
    await nextTick()
    expect(view.find('button', 'C')?.props.type).toBe('primary')
    expect(view.find('button', 'B')?.props.type).toBeUndefined()

    queues.pop()
    await remove()
    await nextTick()
    expect(view.find('empty')).toBeDefined()
    expect(view.find('delete')).toBeUndefined()
  } finally {
    view.app.unmount()
  }
})
