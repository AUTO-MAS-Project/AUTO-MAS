const FRAME_INTERVAL = 1000 / 60

/** 经典与星系共用一个调度策略。高刷屏最多绘制 60 帧，保留间隔余量以免在非整倍刷新率下降速。 */
export const createAnimationFrameScheduler = (
  requestFrame: typeof requestAnimationFrame,
  cancelFrame: typeof cancelAnimationFrame
) => {
  let pendingFrameId: number | null = null

  let nextFrameTime = 0

  const request = (callback: FrameRequestCallback): boolean => {
    if (pendingFrameId !== null) {
      return false
    }

    pendingFrameId = requestFrame(timestamp => {
      pendingFrameId = null
      if (timestamp + 0.5 < nextFrameTime) {
        request(callback)
        return
      }
      if (!nextFrameTime || timestamp - nextFrameTime >= FRAME_INTERVAL) nextFrameTime = timestamp
      nextFrameTime += FRAME_INTERVAL
      callback(timestamp)
    })
    return true
  }

  const cancel = () => {
    nextFrameTime = 0
    if (pendingFrameId === null) {
      return
    }

    cancelFrame(pendingFrameId)
    pendingFrameId = null
  }

  return { request, cancel }
}
