// @vitest-environment vue-client
import { VueQueryPlugin } from '@tanstack/vue-query'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { testView } from '../../../tests/vueRenderer'
import { queryClient } from '@/services/queryClient'
import QueuePage from './QueuePage.vue'
import { useQueueView } from './useQueueView'

const read = vi.hoisted(() => vi.fn())
vi.mock('@/api', () => ({ GetService: { getScriptsApiSettingGetPost: read } }))
vi.mock('@/services/websocket/connection', () => ({}))
vi.mock('@/services/websocket/subscriptions', () => ({}))
vi.mock('@/services/pluginHandoff', () => ({}))
vi.mock('@/composables/useSettingsApi', () => ({ useSettingsApi: () => ({}) }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn() } }))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/views/timeline/index.vue', () => ({ __esModule: true, default: () => h('new') }))
// 旧版页头的切换按钮也要读一次用的是哪套
vi.mock('./index.vue', () => ({
  default: defineComponent(() => (useQueueView(), () => h('old'))),
}))

async function open() {
  const view = testView(defineComponent(() => () => h(QueuePage)))
  view.app.use(VueQueryPlugin, { queryClient })
  view.mount()
  await new Promise(resolve => setTimeout(resolve, 100))
  const shown = view
    .all()
    .filter(el => ['old', 'new'].includes(el.tag))
    .map(el => el.tag)
  view.app.unmount()
  return shown
}

afterEach(() => (queryClient.clear(), read.mockReset(), vi.unstubAllGlobals()))

it('用哪套读得到就照着来；读不到就给旧版，不会一直重读', async () => {
  read.mockResolvedValue({ code: 200, data: { Timeline: { Enabled: true } }, uiSources: [] })
  expect(await open()).toEqual(['new'])
  queryClient.clear()
  read.mockReset().mockRejectedValue(new Error('连不上'))
  expect(await open()).toEqual(['old'])
  expect(read.mock.calls.length).toBeLessThan(4)
})

it('电脑上选了新版，手机上还是旧版，平板照样是新版', async () => {
  read.mockResolvedValue({ code: 200, data: { Timeline: { Enabled: true } }, uiSources: [] })
  const seen = async (userAgent: string) => {
    vi.stubGlobal('navigator', { userAgent })
    queryClient.clear()
    return (await open())[0]
  }
  const android = 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko)'
  expect(await seen(`${android} Chrome/145.0.0.0 Mobile Safari/537.36`)).toBe('old')
  expect(await seen(`${android} Chrome/145.0.0.0 Safari/537.36`)).toBe('new')
  const apple = 'like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko)'
  const app = 'CriOS/145.0.0.0 Mobile/15E148 Safari/604.1'
  expect(await seen(`Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 ${apple} ${app}`)).toBe('old')
  expect(await seen(`Mozilla/5.0 (iPad; CPU OS 18_7 ${apple} ${app}`)).toBe('new')
  const harmony = (device: string) =>
    `Mozilla/5.0 (${device}; OpenHarmony 5.0) AppleWebKit/537.36 (KHTML, like Gecko) ` +
    'Chrome/114.0.0.0 Safari/537.36 ArkWeb/4.1.6.1 Mobile'
  expect(await seen(harmony('Phone'))).toBe('old')
  expect(await seen(harmony('Tablet'))).toBe('new')
})
