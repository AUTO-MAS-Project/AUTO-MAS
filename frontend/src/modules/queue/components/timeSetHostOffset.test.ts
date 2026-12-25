// @vitest-environment vue-client
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick } from 'vue'
import type { Dayjs } from 'dayjs'
import { testView } from '../../../../tests/vueRenderer'
import { setHostUtcOffset } from '@/platform/runtime/hostTime'
import TimeSetManager from './TimeSetManager.vue'

const api = vi.hoisted(() => ({ updateTimeSet: vi.fn() }))
vi.mock('@/platform/config/useTimeSetApi', () => ({
  Service: { updateTimeSetApiQueueTimeUpdatePost: api.updateTimeSet },
}))
vi.mock('@/platform/runtime/environment', () => ({ isRemoteWeb: true }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))
vi.mock('@ant-design/icons-vue', () => ({ PlusOutlined: { render: () => null } }))
vi.mock('@/shared/ui', () => ({
  SectionCard: defineComponent({
    inheritAttrs: false,
    setup:
      (_, { slots }) =>
      () =>
        h('section', slots.default?.()),
  }),
}))
vi.mock('@/platform/ui/DragHandle.vue', () => ({
  default: defineComponent({ inheritAttrs: false, setup: () => () => h('handle') }),
}))
vi.mock('./DraggableTableShell.vue', () => ({
  default: defineComponent({
    inheritAttrs: false,
    props: ['modelValue'],
    setup:
      (props, { slots }) =>
      () =>
        h(
          'rows',
          props.modelValue.map((element: unknown, index: number) => slots.row?.({ element, index }))
        ),
  }),
}))
// 定时行：节点上带出选择器显示的钟点，pick 模拟用户只改分钟
vi.mock('./TimeSetRow.vue', () => ({
  default: defineComponent({
    inheritAttrs: false,
    props: ['record'],
    emits: ['time'],
    setup:
      (props, { emit }) =>
      () =>
        h('time-row', {
          shown: (props.record.timeValue as Dayjs | undefined)?.format('HH:mm'),
          onPick: (minute: number) =>
            emit('time', (props.record.timeValue as Dayjs).minute(minute)),
        }),
  }),
}))

const flush = async () => {
  for (let i = 0; i < 8; i++) await nextTick()
}

describe('远程网页定时：主机偏移晚到', () => {
  beforeEach(() => {
    vi.stubGlobal('window', {
      electronAPI: {
        getLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }),
      },
    })
  })
  afterEach(() => {
    setHostUtcOffset(null)
    vi.unstubAllGlobals()
  })

  it('偏移到位后重算钟点，只改分钟也不会把旧钟点配上新偏移', async () => {
    api.updateTimeSet.mockResolvedValue({ code: 200 })
    // 首屏 ws_meta 超时：先按 UTC 浏览器显示主机北京时间 08:00 的定时
    setHostUtcOffset(0)
    const view = testView(
      defineComponent({
        setup: () => () =>
          h(TimeSetManager, {
            queueId: 'q',
            timeSets: [{ id: 't', time: '2000-01-01T08:00:00+08:00', enabled: true, days: [] }],
          }),
      })
    )
    view.stub({ AButton: 'button', ASpace: 'span' })
    view.mount()
    await flush()
    const row = () => view.all().find(el => el.tag === 'time-row')!
    expect(row().props.shown).toBe('00:00')

    // WebSocket 握手补上主机偏移
    setHostUtcOffset(8 * 60)
    await flush()
    expect(row().props.shown).toBe('08:00')

    ;(row().props.onPick as (minute: number) => void)(5)
    await flush()
    expect(api.updateTimeSet).toHaveBeenCalledWith(
      expect.objectContaining({ data: { Info: { Time: '2000-01-01T08:05:00+08:00' } } })
    )
  })
})
