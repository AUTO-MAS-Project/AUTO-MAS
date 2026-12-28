// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import type { QueueConfig_Info } from '@/api'
import { fire, testView } from '../../../../tests/vueRenderer'
import QueueTriggerSettings from './QueueTriggerSettings.vue'

const updateQueue = vi.hoisted(() => vi.fn(async (_: unknown) => ({ code: 200 })))
vi.mock('@/composables/useQueueApi', () => ({ queueApi: { updateQueue } }))
vi.mock('@/utils/hostTime', () => ({ restartSelfUnavailable: () => false }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn() } }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/components/ui/FieldLabelWithHint.vue', () => ({ default: () => null }))
vi.mock('@/components/SettingToggleButton.vue', () => ({
  default: defineComponent({
    inheritAttrs: false,
    setup:
      (_, { attrs }) =>
      () =>
        h('toggle', attrs),
  }),
}))

async function setCycle(on: boolean, info: QueueConfig_Info) {
  updateQueue.mockClear()
  const view = testView(
    defineComponent(() => () => h(QueueTriggerSettings, { queueId: 'q', info }))
  )
  const slotted = ['AForm', 'ARow', 'ACol', 'AFormItem', 'ASelect', 'ASelectOption', 'AInputNumber']
  view.stub(Object.fromEntries(slotted.map(name => [name, 'box'])))
  view.mount()
  const cycle = view.all().filter(el => el.tag === 'toggle')[1]
  await fire(cycle, 'onChange', on)
  view.app.unmount()
  return updateQueue.mock.lastCall![0]
}

it('接在别的队列后面的，自己打开循环就不接了；关掉和本来没接的只写循环', async () => {
  const behind = { FollowQueueId: 'front' }
  expect(await setCycle(true, behind)).toEqual({
    queueId: 'q',
    data: { Info: { CycleEnabled: true, FollowQueueId: null } },
  })
  expect(await setCycle(false, behind)).toEqual({
    queueId: 'q',
    data: { Info: { CycleEnabled: false } },
  })
  expect(await setCycle(true, {})).toEqual({
    queueId: 'q',
    data: { Info: { CycleEnabled: true } },
  })
})
