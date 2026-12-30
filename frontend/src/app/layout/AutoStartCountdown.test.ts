// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import { Service, TaskTriggerReason, type AutoStartCountdownSnapshot, type OutBase } from '@/api'
import { dispatchMessage } from '@/core/websocket/subscriptions'
import { WS_AUTO_START_COUNTDOWN, WS_ID_MAIN } from '@/core/websocket/types'
import { deferred, fire, testView } from '../../../tests/vueRenderer'
import AutoStartCountdown from './AutoStartCountdown.vue'

vi.hoisted(() => {
  vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ warn: vi.fn() }) } })
})
vi.mock('@/core/websocket/connection', () => ({
  onConnected: () => () => {},
  onDisconnected: () => () => {},
}))
vi.mock('@/shared/ui/AppModal.vue', async () => {
  const { defineComponent } = await import('vue')
  return {
    default: defineComponent({
      props: { open: Boolean },
      setup:
        (props, { slots }) =>
        () =>
          props.open ? slots.default?.() : null,
    }),
  }
})

it('迟到的快照不覆盖推送，跳过一条队列只提交一次并保留另一条', async () => {
  vi.stubGlobal('document', { hasFocus: () => true })
  const initial = deferred<AutoStartCountdownSnapshot>()
  const reply = deferred<OutBase>()
  vi.spyOn(Service, 'getAutoStartCountdownApiDispatchAutoStartCountdownGet').mockReturnValue(
    initial.promise
  )
  const decide = vi
    .spyOn(Service, 'decideAutoStartApiDispatchAutoStartDecidePost')
    .mockReturnValue(reply.promise)
  const view = testView(AutoStartCountdown)
  view.app.use(createI18n({ legacy: false, locale: 'zh', missingWarn: false, fallbackWarn: false }))
  view.stub({ 'a-button': 'button', 'a-progress': 'progress' })
  view.mount()
  try {
    const item = { trigger: TaskTriggerReason.TIMED, remaining: 5, duration: 5 }
    const items = [
      { ...item, token: 'first', name: '早班' },
      { ...item, token: 'second', name: '晚班' },
    ]
    dispatchMessage({ id: WS_ID_MAIN, type: WS_AUTO_START_COUNTDOWN, data: { items } })
    initial.resolve({ items: [] })
    await initial.promise
    await nextTick()
    expect(view.text()).toContain('早班')
    const skip = view.find('button', 'core.autoStart.skip')!
    await fire(skip, 'onClick')
    await fire(skip, 'onClick')
    expect(decide).toHaveBeenCalledExactlyOnceWith({ token: 'first', action: 'skip' })
    reply.resolve({ code: 200 })
    await reply.promise
    await nextTick()
    expect(view.text()).not.toContain('早班')
    expect(view.text()).toContain('晚班')
  } finally {
    view.app.unmount()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})
