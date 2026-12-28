// @vitest-environment vue-client
import { QueryClient, useQuery, VueQueryPlugin } from '@tanstack/vue-query'
import { expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, nextTick, shallowRef } from 'vue'
import { testView } from '../../../tests/vueRenderer'
import { createClock } from './model/clock'
import { useTimelineData } from './useTimelineData'

const api = vi.hoisted(() => ({
  fetchRuns: vi.fn(),
  fetchBoard: vi.fn(async () => ({})),
  fetchRunLog: vi.fn(),
}))
vi.mock('./timelineApi', () => ({ ...api, queueSource: () => ({ index: [], data: {} }) }))
vi.mock('@/composables/useSettingsApi', () => ({ useSettingsApi: () => ({}) }))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/services/configUiSync', () => ({ useConfigQuery: useQuery }))

const settle = async () => {
  await new Promise(resolve => setTimeout(resolve))
  await nextTick()
}

it('跑完一般只重读今天的；昨天受理的，零点前跑完的几块在昨天那一份里，也重读', async () => {
  const today = new Date(2026, 11, 24)
  const clock = shallowRef(createClock(today))
  const written: { recordId: string }[] = []
  api.fetchRuns.mockImplementation(async (from: Date) => (from < today ? [...written] : []))
  let data!: ReturnType<typeof useTimelineData>
  const view = testView(
    defineComponent(() => {
      data = useTimelineData(computed(() => clock.value))
      return () => null
    })
  )
  view.app.use(VueQueryPlugin, { queryClient: new QueryClient() })
  view.mount()
  await settle()
  written.push({ recordId: '零点前跑完的' })
  api.fetchRuns.mockClear()
  await data.reloadRecords(false)
  expect(api.fetchRuns).toHaveBeenCalledOnce()
  expect(data.records.value).toEqual([])
  await data.reloadRecords(true)
  await settle()
  expect(data.records.value).toEqual(written)
  view.app.unmount()
})
