import { effectScope, ref } from 'vue'
import { expect, it, vi } from 'vite-plus/test'
import { useSessionPreviewBounds } from './useSessionPreviewBounds'
import { useSessionPreviewControl } from './useSessionPreviewControl'

it('同帧只上报最新位置，失败后允许重报，重新启动可强制同步', async () => {
  const scope = effectScope()
  let width = 300
  const element = { getBoundingClientRect: () => ({ width }) } as HTMLElement
  const send = vi.fn().mockRejectedValueOnce(new Error('busy')).mockResolvedValue(undefined)
  const frames: FrameRequestCallback[] = []
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => frames.push(callback))
  try {
    const bounds = scope.run(() =>
      useSessionPreviewBounds(
        () => element,
        rect => ({ x: 0, y: 0, width: rect.width, height: 200 }),
        send
      )
    )!
    bounds.reportBounds()
    width = 500
    bounds.reportBounds()
    expect(frames).toHaveLength(1)
    frames.shift()!(0)
    expect(send).toHaveBeenCalledWith({ x: 0, y: 0, width: 500, height: 200 })
    await Promise.resolve()
    bounds.reportBounds()
    frames.shift()!(1)
    bounds.reportBounds()
    frames.shift()!(2)
    expect(send).toHaveBeenCalledTimes(2)
    bounds.syncBoundsNow()
    expect(send).toHaveBeenCalledTimes(3)
  } finally {
    scope.stop()
    vi.unstubAllGlobals()
  }
})

it('取消接管不显示警告，重试时请求失败才提示切换失败', async () => {
  const scope = effectScope()
  const request = vi.fn().mockResolvedValueOnce('cancelled').mockRejectedValueOnce(new Error())
  try {
    const control = scope.run(() => useSessionPreviewControl(() => 'manual', request))!
    await control.changeControlMode('mas')
    expect(control.controlNotice.value).toBeUndefined()
    await control.changeControlMode('mas')
    expect(control.controlNotice.value).toBe('failed')
  } finally {
    scope.stop()
  }
})

it('切换期间防止重复操作，旧会话的回执不会覆盖新会话的失败提示', async () => {
  const scope = effectScope()
  const session = ref(1)
  let confirm!: (value: 'mas') => void
  const pending = new Promise<'mas'>(resolve => {
    confirm = resolve
  })
  const request = vi.fn().mockReturnValueOnce(pending).mockResolvedValue('manual')
  try {
    const control = scope.run(() =>
      useSessionPreviewControl(
        () => 'manual',
        request,
        () => session.value
      )
    )!
    const first = control.changeControlMode('mas')
    await control.changeControlMode('mas')
    expect(request).toHaveBeenCalledTimes(1)
    session.value++
    await control.changeControlMode('mas')
    expect(control.controlNotice.value).toBe('failed')
    confirm('mas')
    await first
    expect(control.controlNotice.value).toBe('failed')
  } finally {
    scope.stop()
  }
})
