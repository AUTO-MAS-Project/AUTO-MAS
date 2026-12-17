import { effectScope, ref } from 'vue'
import { describe, expect, it, vi } from 'vite-plus/test'
import { useModalCloseGuard } from './useModalCloseGuard'

function createDeferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(r => {
    resolve = r
  })
  return { promise, resolve }
}

describe('useModalCloseGuard', () => {
  it('连续触发关闭共用同一次待决确认，确认后仅关闭一次', async () => {
    const scope = effectScope()
    const open = ref(true)
    const deferred = createDeferred<boolean>()
    const confirmDiscard = vi.fn(() => deferred.promise)
    const onClose = vi.fn(() => {
      open.value = false
    })

    const guard = scope.run(() =>
      useModalCloseGuard({
        open,
        dirty: () => true,
        submitting: () => false,
        confirmDiscard,
        onClose,
      })
    )!

    const p1 = guard.requestClose()
    const p2 = guard.requestClose()
    expect(p1).toBe(p2)
    expect(confirmDiscard).toHaveBeenCalledTimes(1)

    deferred.resolve(true)
    await expect(Promise.all([p1, p2])).resolves.toEqual([true, true])
    expect(open.value).toBe(false)
    expect(onClose).toHaveBeenCalledTimes(1)

    scope.stop()
  })

  it('取消确认后解除待决锁，再次关闭可重新弹出确认；卸载后旧确认不触发关闭', async () => {
    const scope = effectScope()
    const open = ref(true)
    const first = createDeferred<boolean>()
    const second = createDeferred<boolean>()
    const confirmDiscard = vi
      .fn<() => Promise<boolean>>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise)
    const onClose = vi.fn(() => {
      open.value = false
    })

    const guard = scope.run(() =>
      useModalCloseGuard({
        open,
        dirty: () => true,
        submitting: () => false,
        confirmDiscard,
        onClose,
      })
    )!

    const p1 = guard.requestClose()
    first.resolve(false)
    await expect(p1).resolves.toBe(false)
    expect(open.value).toBe(true)

    const p2 = guard.requestClose()
    expect(confirmDiscard).toHaveBeenCalledTimes(2)
    scope.stop()
    second.resolve(true)
    await expect(p2).resolves.toBe(false)
    expect(onClose).not.toHaveBeenCalled()
  })
})
