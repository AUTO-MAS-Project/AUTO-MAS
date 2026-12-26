// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, h, nextTick, ref } from 'vue'
import { fire, testView } from '../../../../tests/vueRenderer'
import { provideTimeline, type TimelineContext } from '../context'
import { item, queue, run } from '../model/editFixtures'
import type { TimelineRun, TimelineScript } from '../model/types'
import RunPanel from './RunPanel.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key, locale: ref('zh-CN') }) }))
vi.mock('@/router', () => ({ navigateTo: vi.fn() }))
vi.mock('@/components/ui', () => {
  const box = defineComponent(
    (_, { slots }) =>
      () =>
        h('box', slots.default?.())
  )
  return { PageSurface: box, OptionCapsule: box, NoData: box }
})
vi.mock('./AccountPane.vue', () => ({ default: () => null }))
vi.mock('./SettingPane.vue', () => ({ default: () => null }))
vi.mock('./RunLog.vue', () => ({ default: () => null }))
vi.mock('./RunIcon.vue', () => ({ default: () => null }))
vi.mock('./useRemove', () => ({ useRemove: () => ({}) }))

const user = (id: string, enabled = true) => ({ id, name: id, enabled })

function mount(current: TimelineRun, users: TimelineScript['users'], picked: string[] | null) {
  const script = ref({ id: 'gi', name: 'gi', lane: 'main', users } as TimelineScript)
  const plan = { lanes: [], queues: [queue('gi', [item('gi', 'main', { users: picked })])] }
  const start = vi.fn()
  const view = testView(
    defineComponent(() => {
      provideTimeline({
        now: ref(0),
        beat: ref(0),
        plan: computed(() => plan),
        runs: computed(() => [current]),
        live: computed(() => []),
        gaps: computed(() => []),
        lanes: computed(() => []),
        addableLanes: computed(() => []),
        current: computed(() => current),
        selection: ref({ runKey: current.key, itemId: current.itemId, scriptId: 'gi' }),
        picking: ref(false),
        picks: ref(null),
        tab: ref('accounts'),
        stopping: ref(new Set()),
        scriptOf: () => script.value,
        itemOf: () => plan.queues[0].items[0],
        queueOf: () => plan.queues[0],
        isStarting: () => false,
        start,
      } as unknown as TimelineContext)
      return () => h(RunPanel)
    })
  )
  view.stub({ AButton: 'button', ATag: 'tag' })
  view.mount()
  const button = (key: string) => view.find('button', `core.timeline.panel.${key}`)!
  return { script, start, button, unmount: () => view.app.unmount() }
}

it('再跑一次还是那几个账号；都停用了就不能点，不会变成跑全部', async () => {
  const over = run('gi', 0, 10, { state: 'done', users: ['a'] })
  const view = mount(over, [user('a'), user('b')], null)
  await fire(view.button('again'), 'onClick')
  expect(view.start).toHaveBeenCalledWith('gi', ['a'])
  view.script.value = { ...view.script.value, users: [user('a', false), user('b')] }
  await nextTick()
  expect(view.button('again').props.disabled).toBe(true)
  view.unmount()
})

it('那一次本来就是全部账号，再跑一次还是全部', async () => {
  const over = run('gi', 0, 10, { state: 'done', users: ['a', 'b'] })
  const view = mount(over, [user('a'), user('b')], ['a'])
  await fire(view.button('again'), 'onClick')
  expect(view.start).toHaveBeenCalledWith('gi', null)
  view.unmount()
})

it('这一项存着的账号都没了，立即运行不能点', () => {
  const planned = run('gi', 0, 10, { state: 'plan' })
  const gone = mount(planned, [user('b')], ['a'])
  expect(gone.button('runNow').props.disabled).toBe(true)
  gone.unmount()
  const all = mount(planned, [user('b')], null)
  expect(all.button('runNow').props.disabled).toBe(false)
  all.unmount()
})
