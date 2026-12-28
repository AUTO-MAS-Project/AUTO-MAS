// @vitest-environment vue-client
import { beforeEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref } from 'vue'
import { fire, testView } from '../../../../tests/vueRenderer'
import QueueViewSwitch from './QueueViewSwitch.vue'

const mocks = vi.hoisted(() => ({ choose: vi.fn(async () => {}), go: vi.fn() }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('../useQueueView', () => ({
  useQueueView: () => ({ saving: ref(false), choose: mocks.choose }),
}))
vi.mock('@/router', () => ({ navigateTo: mocks.go }))
const route = vi.hoisted(() => ({ query: {} as Record<string, string> }))
vi.mock('vue-router', () => ({ useRoute: () => route }))

async function click(to: 'new' | 'old') {
  const view = testView(defineComponent(() => () => h(QueueViewSwitch, { to })))
  view.stub({ AButton: 'button' })
  view.mount()
  await fire(
    view.all().find(el => el.tag === 'button')!,
    'onClick'
  )
  view.app.unmount()
}

beforeEach(() => vi.clearAllMocks())

it('记下用哪套；从新版里点过来看旧界面的，也换得回新版', async () => {
  await click('new')
  expect(mocks.choose).toHaveBeenLastCalledWith(true)
  await click('old')
  expect(mocks.choose).toHaveBeenLastCalledWith(false)
  expect(mocks.go).not.toHaveBeenCalled()
  route.query = { classic: '1' }
  await click('new')
  expect(mocks.go).toHaveBeenCalledWith('/queue', { replace: true })
})
