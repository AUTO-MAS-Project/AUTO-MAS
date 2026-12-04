import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { useSettingSaveState } from './useSettingSaveState'

const saveState = useSettingSaveState()

// 模块级状态在用例之间需要回到初始值：重试一次空操作即可清空失败计数。
const resetState = async () => {
  saveState.registerRetry(async () => {})
  await saveState.retry()
  vi.advanceTimersByTime(5000)
}

describe('useSettingSaveState', () => {
  beforeEach(async () => {
    vi.useFakeTimers()
    await resetState()
  })

  afterEach(() => {
    saveState.registerRetry(null)
    vi.useRealTimers()
  })

  it('保存中 → 已保存，停留后回到无提示', () => {
    saveState.markSaving()
    expect(saveState.state.phase).toBe('saving')

    saveState.settle()
    expect(saveState.state.phase).toBe('saved')

    vi.advanceTimersByTime(1999)
    expect(saveState.state.phase).toBe('saved')
    vi.advanceTimersByTime(1)
    expect(saveState.state.phase).toBe('idle')
  })

  it('保存中再次入队不会丢掉保存中状态', () => {
    saveState.markSaving()
    saveState.markSaving()
    expect(saveState.state.phase).toBe('saving')
  })

  it('失败后保持失败态，不会被队列排空覆盖成已保存', () => {
    saveState.markSaving()
    saveState.recordFailure()
    saveState.settle()
    expect(saveState.state.phase).toBe('failed')

    vi.advanceTimersByTime(10_000)
    expect(saveState.state.phase).toBe('failed')
  })

  it('重试重放已登记的失败改动，成功后回到已保存', async () => {
    const replay = vi.fn(async () => {})
    saveState.markSaving()
    saveState.recordFailure()
    saveState.settle()

    saveState.registerRetry(replay)
    await saveState.retry()
    expect(replay).toHaveBeenCalledTimes(1)
    expect(saveState.state.phase).toBe('idle')

    // 重放仍走保存队列：入队即保存中，排空后结算
    saveState.markSaving()
    saveState.settle()
    expect(saveState.state.phase).toBe('saved')
  })

  it('重放再次失败时回到失败态', async () => {
    saveState.markSaving()
    saveState.recordFailure()
    saveState.settle()

    saveState.registerRetry(async () => {
      throw new Error('仍然失败')
    })
    await saveState.retry()
    expect(saveState.state.phase).toBe('failed')
  })

  it('保存中不触发重试，避免重放与正在进行的保存互相覆盖', async () => {
    const replay = vi.fn(async () => {})
    saveState.registerRetry(replay)
    saveState.markSaving()
    await saveState.retry()
    expect(replay).not.toHaveBeenCalled()
    expect(saveState.state.phase).toBe('saving')
  })

  it('没有登记重试入口时重试是空操作', async () => {
    saveState.registerRetry(null)
    saveState.markSaving()
    saveState.recordFailure()
    saveState.settle()
    await saveState.retry()
    expect(saveState.state.phase).toBe('failed')
  })
})
