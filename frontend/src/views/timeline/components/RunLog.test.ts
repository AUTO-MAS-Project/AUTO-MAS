// @vitest-environment vue-client
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, h, nextTick, reactive, ref } from 'vue'
import type { TaskRuntimeState } from '@/composables/useTaskRuntimeState'
import { testView } from '../../../../tests/vueRenderer'
import { provideTimeline, type TimelineContext } from '../context'
import { createClock } from '../model/clock'
import type { TimelineRun } from '../model/types'
import RunLog from './RunLog.vue'
import type { RunPanelState } from './useRunPanel'

const panelProps = vi.hoisted(() => ({ value: {} as Record<string, unknown> }))
vi.mock('@/views/scheduler/SchedulerLogPanel.vue', () => ({
  default: defineComponent({
    inheritAttrs: false,
    setup:
      (_, { attrs }) =>
      () => {
        panelProps.value = { ...attrs }
        return h('log')
      },
  }),
}))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key, locale: ref('zh-CN') }) }))

const past = (more: Partial<TimelineRun> = {}) =>
  ({
    key: 'a',
    taskId: 't1',
    recordId: 'r1',
    recorded: true,
    itemId: 'i1',
    scriptId: 's1',
    power: null,
    count: 1,
    start: 600,
    end: 630,
    state: 'done',
    ...more,
  }) as TimelineRun

async function mount(
  run: TimelineRun | null,
  logs: Record<string, string>,
  runtime?: Partial<TaskRuntimeState>
) {
  const panel = reactive({ run, item: null, script: null }) as unknown as RunPanelState
  const logAt = ref<number | null>(null)
  const logOf = vi.fn((id: string) => Promise.resolve(logs[id] ?? ''))
  const view = testView(
    defineComponent(() => {
      provideTimeline({
        clock: computed(() => createClock(new Date(2026, 11, 23))),
        now: ref(700),
        runs: computed(() => (panel.run ? [panel.run] : [])),
        runtimeOf: () => runtime,
        logOf,
        logAt,
      } as unknown as TimelineContext)
      return () => h(RunLog, { panel })
    })
  )
  view.app.use(VueQueryPlugin, { queryClient: new QueryClient() })
  view.mount()
  const settle = async () => {
    await new Promise(resolve => setTimeout(resolve))
    await nextTick()
  }
  await settle()
  const shown = () => ({
    log: panelProps.value['log-content'],
    mode: panelProps.value['external-log-mode'],
    line: (panelProps.value['jump-to'] as { line: number } | undefined)?.line,
    empty: panelProps.value['empty-text'],
  })
  return { panel, logAt, logOf, settle, shown, unmount: () => view.app.unmount() }
}

it('跑过的取它自己的日志，点在哪一刻就翻到哪；换一块不留上一块的', async () => {
  const view = await mount(past(), { r1: '10:00:01 甲\n10:20:00 乙', r2: '另一次' })
  expect(view.shown()).toMatchObject({
    log: '10:00:01 甲\n10:20:00 乙',
    mode: 'browse',
    line: 1,
  })
  view.logAt.value = 625
  await view.settle()
  expect(view.shown().line).toBe(2)

  view.panel.run = past({ key: 'b', recordId: 'r2' })
  await nextTick()
  expect(view.shown().log).toBe('')
  await view.settle()
  expect(view.shown().log).toBe('另一次')
  view.unmount()
})

it('在跑的看运行状态，不取记录', async () => {
  const view = await mount(
    past({ recordId: null, state: 'running', end: null }),
    {},
    { log: '正在推的' }
  )
  expect(view.shown()).toMatchObject({ log: '正在推的', mode: 'follow', line: undefined })
  expect(view.logOf).not.toHaveBeenCalled()
  view.unmount()
})

it('队列还在跑，看前面跑完的那一项，不放后一项正在推的日志', async () => {
  const run = past({ recorded: false, count: 2 })
  const view = await mount(run, {}, { log: '第二项正在推的' })
  expect(view.shown()).toMatchObject({ log: '', mode: 'browse', empty: '' })
  view.unmount()
})

it('日志已经没了和还没跑过分开写', async () => {
  const gone = await mount(past(), {})
  expect(gone.shown().empty).toBe('core.timeline.panel.noLog')
  gone.unmount()
  const never = await mount(null, {})
  expect(never.shown().empty).toBe('core.timeline.panel.neverRan')
  never.unmount()
})
