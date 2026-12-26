// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import type { QueueConfig_Cycle } from '@/api'
import { testView } from '../../../../tests/vueRenderer'
import QueueCycleSettings from './QueueCycleSettings.vue'

const words = vi.hoisted(() => [] as string[])
vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => (words.push(key.split('.').at(-1)!), key) }),
}))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn() } }))
vi.mock('@/api', () => ({}))
vi.mock('@/components/ui', () => ({ SectionCard: { template: '<div><slot /></div>' } }))
vi.mock('@/composables/useQueueApi', () => ({ queueApi: {} }))
vi.mock('@/services/backgroundTasks', () => ({
  triggerBusy: () => false,
  waitForBackgroundTask: vi.fn(),
}))

function shown(cycle: QueueConfig_Cycle): string[] {
  words.length = 0
  const view = testView(defineComponent(() => () => h(QueueCycleSettings, { queueId: 'q', cycle })))
  view.mount()
  view.app.unmount()
  return words.filter(word => /Hint$|followInterval/.test(word))
}

it('用户指定了下次的能恢复自动；从跑完算起的，下次是后端写的，不当成指定的', () => {
  const NextRunAtOverride = '2026-12-24T10:00:00+08:00'
  expect(shown({ NextRunAtOverride: null })).toEqual(['autoHint'])
  expect(shown({ NextRunAtOverride })).toEqual(['manualHint', 'followInterval'])
  expect(shown({ NextRunAtOverride, IntervalAnchor: 'finish' })).toEqual(['finishHint'])
})
