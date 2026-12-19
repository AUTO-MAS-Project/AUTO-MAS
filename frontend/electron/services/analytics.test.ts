import { afterEach, expect, it, vi } from 'vite-plus/test'
import { AnalyticsService, type AnalyticsPayload } from './analytics'

function start() {
  vi.useFakeTimers({ now: new Date('2026-12-01T23:50:00Z') })
  const send = vi.fn<(payload: AnalyticsPayload) => Promise<void>>().mockResolvedValue(undefined)
  const service = new AnalyticsService({
    isAllowed: () => true,
    systemProps: () => ({
      isDebug: false,
      locale: 'test',
      osName: 'Windows',
      osVersion: 'test',
      engineName: 'Chromium',
      engineVersion: 'test',
      appVersion: 'test',
      sdkVersion: 'test',
    }),
    send,
  })
  service.setEnabled(true)
  const check = () =>
    service.recordMainEvent(service.getContext(), { name: 'app_running_daily', props: {} })
  return { service, check, send }
}

afterEach(() => {
  vi.useRealTimers()
})

it('连续执行跨 UTC 午夜时换会话，当日已收到业务事件就不再补报', async () => {
  const { service, check, send } = start()
  service.recordAppStarted()
  await vi.advanceTimersByTimeAsync(20 * 60_000)
  service.recordRendererEvent(service.getContext(), {
    name: 'script_run_started',
    props: { mode: 'AutoProxy', script_type: 'MAA' },
  })
  await vi.advanceTimersByTimeAsync(0)
  check()
  await vi.advanceTimersByTimeAsync(0)
  const events = send.mock.calls.map(([event]) => event)
  expect(events.map(event => event.eventName)).toEqual(['app_started', 'script_run_started'])
  expect(events[1].sessionId).not.toBe(events[0].sessionId)
})

it('长时间静置只报当天，失败不占用当天名额，唤醒与定时检查不会重复发送', async () => {
  const { service, check, send } = start()
  service.recordAppStarted()
  await vi.advanceTimersByTimeAsync(48 * 60 * 60_000)
  send.mockRejectedValueOnce(new Error('offline'))
  check()
  await vi.advanceTimersByTimeAsync(60_000)
  check()
  check()
  await vi.advanceTimersByTimeAsync(60_000)
  check()
  await vi.advanceTimersByTimeAsync(0)
  expect(send.mock.calls.map(([event]) => [event.eventName, event.timestamp])).toEqual([
    ['app_started', '2026-12-01T23:50:00.000Z'],
    ['app_running_daily', '2026-12-03T23:50:00.000Z'],
    ['app_running_daily', '2026-12-03T23:51:00.000Z'],
  ])
})

it('每日运行记录仅限主进程且无自定义字段，停采时丢弃待发事件', async () => {
  const { service, check, send } = start()
  const context = service.getContext()
  service.recordRendererEvent(context, { name: 'app_running_daily', props: {} })
  await vi.advanceTimersByTimeAsync(0)
  check()
  service.setEnabled(false)
  service.setEnabled(true)
  await vi.advanceTimersByTimeAsync(0)
  expect(send).not.toHaveBeenCalled()
  check()
  await vi.advanceTimersByTimeAsync(0)
  expect(send.mock.calls.map(([event]) => event.props)).toEqual([{}])
})
