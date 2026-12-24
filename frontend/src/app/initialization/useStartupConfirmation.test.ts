import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { effectScope, nextTick, shallowRef } from 'vue'
import type { StartupPlan } from '../../../electron/services/runtime/pluginConflictReport'
import { useStartupConfirmation } from './useStartupConfirmation'

function plan(operationId: string, uninstalls: string[] = []): StartupPlan {
  return { operationId, choices: [], changes: { uninstalls, resolved: [] } }
}
const current = shallowRef(plan('a'))
const respond = vi.fn(async (_accepted: boolean) => {})
let scope = effectScope()
function mount() {
  return scope.run(() => useStartupConfirmation(current, respond))!
}
beforeEach(() => {
  vi.useFakeTimers()
  current.value = plan('a')
  scope = effectScope()
  respond.mockClear()
})
afterEach(() => {
  scope.stop()
  vi.useRealTimers()
})
it('无人操作满十秒才确认，交互重置等待时间，等待回复期间不能重复提交', async () => {
  const review = mount()
  await vi.advanceTimersByTimeAsync(9000)
  expect(review.remaining.value).toBe(1)
  review.reset()
  await vi.advanceTimersByTimeAsync(9999)
  expect(respond).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(1)
  await review.answer(false)
  expect(respond).toHaveBeenCalledExactlyOnceWith(true)
})
it('暂停、恢复计时和取消不会触发延迟确认', async () => {
  const review = mount()
  review.paused.value = true
  await vi.advanceTimersByTimeAsync(12000)
  review.paused.value = false
  await vi.advanceTimersByTimeAsync(9500)
  await review.answer(false)
  await vi.advanceTimersByTimeAsync(12000)
  expect(respond).toHaveBeenCalledExactlyOnceWith(false)
})
it('计划替换后重新计时，含临时移出项或页面已卸载时不自动确认', async () => {
  const review = mount()
  await vi.advanceTimersByTimeAsync(9000)
  current.value = plan('b')
  await vi.advanceTimersByTimeAsync(9000)
  current.value = plan('c', ['plugin'])
  await vi.advanceTimersByTimeAsync(11000)
  expect(review.automatic.value).toBe(false)
  current.value = plan('d')
  await nextTick()
  scope.stop()
  await vi.advanceTimersByTimeAsync(11000)
  expect(respond).not.toHaveBeenCalled()
})
it('回复失败后暂停，允许手动重试', async () => {
  respond.mockRejectedValueOnce(new Error('stale'))
  const review = mount()
  await vi.advanceTimersByTimeAsync(22000)
  expect(review.failed.value).toBe(true)
  expect(respond).toHaveBeenCalledTimes(1)
  await review.answer(true)
  expect(respond).toHaveBeenCalledTimes(2)
})
