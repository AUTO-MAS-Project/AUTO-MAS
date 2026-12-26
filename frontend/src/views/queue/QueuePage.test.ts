// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, KeepAlive, nextTick, ref } from 'vue'
import { testView } from '../../../tests/vueRenderer'
import QueuePage from './QueuePage.vue'

const state = vi.hoisted(() => ({ timeline: null as unknown as { value: boolean | null } }))
const mounts = vi.hoisted(() => ({ old: 0, new: 0 }))
vi.mock('./useQueueView', () => ({ useQueueView: () => ({ timeline: state.timeline }) }))
vi.mock('./index.vue', () => ({
  default: defineComponent(() => (mounts.old++, () => h('old'))),
}))
vi.mock('@/views/timeline/index.vue', () => ({
  __esModule: true,
  default: defineComponent(() => (mounts.new++, () => h('new'))),
}))

function mount(timeline: boolean | null) {
  state.timeline = ref(timeline)
  const here = ref(true)
  const classic = ref(false)
  const view = testView(
    defineComponent(
      () => () =>
        h(KeepAlive, () => (here.value ? h(QueuePage, { classic: classic.value }) : h('elsewhere')))
    )
  )
  view.mount()
  const shown = async () => {
    // 新版那一页是现取的
    await new Promise(resolve => setTimeout(resolve))
    await nextTick()
    return view
      .all()
      .filter(el => ['old', 'new'].includes(el.tag))
      .map(el => el.tag)
  }
  return { here, classic, shown, unmount: () => view.app.unmount() }
}

afterEach(() => Object.assign(mounts, { old: 0, new: 0 }))

it('没读到用哪套时先空着；读到了、换了，马上跟着换', async () => {
  const page = mount(null)
  expect(await page.shown()).toEqual([])
  state.timeline.value = false
  expect(await page.shown()).toEqual(['old'])
  state.timeline.value = true
  expect(await page.shown()).toEqual(['new'])
  page.classic.value = true
  expect(await page.shown()).toEqual(['old'])
  page.unmount()
})

it('去别的页再回来：新版还是原来那个，旧版重新打开', async () => {
  for (const timeline of [true, false]) {
    const page = mount(timeline)
    await page.shown()
    page.here.value = false
    await page.shown()
    page.here.value = true
    expect(await page.shown()).toEqual([timeline ? 'new' : 'old'])
    page.unmount()
  }
  expect(mounts).toEqual({ new: 1, old: 2 })
})
