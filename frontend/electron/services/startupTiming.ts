import { getLogger } from './logger'

/** 主进程的本地启动计时；累计值以 Node Performance 的进程起点为准。 */
export function recordDesktopStartup(name: string, startedAt = 0): void {
  const finishedAt = performance.now()
  getLogger('启动计时').info(
    `[启动计时] 桌面/${name}，阶段 ${(finishedAt - startedAt).toFixed(1)} ms，累计 ${finishedAt.toFixed(1)} ms`
  )
}

/** 仍须通过主窗口和具体入口校验；源码入口只允许本机开发服务器。 */
export function isDesktopLaunchLocalUrl(value?: string): boolean {
  if (!value) return false
  try {
    const url = new URL(value)
    return (
      (url.protocol === 'file:' && !url.hostname) ||
      (['http:', 'https:'].includes(url.protocol) &&
        ['127.0.0.1', '[::1]', 'localhost'].includes(url.hostname))
    )
  } catch {
    return false
  }
}

type LaunchResult = { success: boolean; code?: string; error?: string }

/** 只由拥有单实例锁的主进程创建一次；行首已有本地时间，PID 用于配对。 */
export function beginDesktopLaunchTiming() {
  const logger = getLogger('启动计时')
  const identity = `PID ${process.pid}`
  logger.info(`[启动计时] 桌面/本次启动开始，${identity}`)

  let initialResult: LaunchResult | undefined
  let ownsBackend = false
  let windowUsable = false
  let finished = false
  let presented = false
  let resolveDuration: (seconds: string | null) => void
  const duration = new Promise<string | null>(resolve => {
    resolveDuration = resolve
  })

  function settle(result: LaunchResult) {
    finished = true
    const seconds = (performance.now() / 1000).toFixed(1)
    if (result.success) {
      // 以主界面首次可用结算，不把 Runtime 单次握手当成业务就绪。
      const scope = ownsBackend ? '' : '（不含外部后端就绪）'
      logger.info(
        `[启动计时] 桌面/本次启动流程完成，${identity}，到主界面可用耗时 ${seconds} 秒${scope}`
      )
      resolveDuration(seconds)
    } else {
      const state = result.code === 'OPERATION_CANCELLED' ? '取消' : '失败'
      const details = result.error ?? result.code
      logger.warn(
        `[启动计时] 桌面/本次启动${state}，${identity}，耗时 ${seconds} 秒` +
          (details ? `：${details}` : '')
      )
      resolveDuration(null)
    }
  }

  function settleWhenUsable() {
    if (!finished && initialResult && (!initialResult.success || windowUsable)) {
      settle(initialResult)
    }
  }

  return {
    finishStartup(result: LaunchResult, owned: boolean) {
      if (initialResult || finished) return
      initialResult = result
      ownsBackend = owned
      settleWhenUsable()
    },
    markWindowUsable() {
      windowUsable = true
      settleWhenUsable()
    },
    async takeForWindow(isCurrentVisibleWindow: () => boolean): Promise<string | null> {
      const seconds = await duration
      if (seconds === null || presented || !isCurrentVisibleWindow()) return null
      presented = true
      return seconds
    },
    cancelIfPending() {
      if (!finished) settle({ success: false, code: 'OPERATION_CANCELLED' })
    },
  }
}
