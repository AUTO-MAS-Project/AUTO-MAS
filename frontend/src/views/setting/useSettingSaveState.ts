// 设置即时保存的可见状态：页面头部据此显示「保存中 / 已保存 / 保存失败 + 重试」。
//
// 设置改动是即时保存的，之前只有失败时的 message 提示：用户拨完开关看不到任何
// 「正在写、已经写好」的反馈，也分不清失败的是哪一次改动。这里把保存链路的结果
// 汇总成一个模块级状态，供持久化层登记、供页面头部展示。
//
// 阶段由保存队列驱动而不是逐次计数：同一 key 的连续改动会在队列里合并成一次，
// 按次计数会漏掉被合并的那几次，状态就永远停在「保存中」。
import { reactive, readonly } from 'vue'

export type SettingSavePhase = 'idle' | 'saving' | 'saved' | 'failed'

interface SettingSaveState {
  phase: SettingSavePhase
  /** 失败且尚未重试的改动数；大于 0 时保持失败态，直到重试清空 */
  failedCount: number
}

/** 「已保存」停留多久后回到无提示状态 */
const SAVED_HOLD_MS = 2000

const state = reactive<SettingSaveState>({ phase: 'idle', failedCount: 0 })
let savedTimer: ReturnType<typeof setTimeout> | undefined
let retryHandler: (() => Promise<void>) | null = null

export function useSettingSaveState() {
  return {
    state: readonly(state),
    /** 队列里还有没落盘的改动 */
    markSaving(): void {
      clearTimeout(savedTimer)
      state.phase = 'saving'
    },
    /** 登记一次保存失败；失败态会一直留到用户重试 */
    recordFailure(): void {
      state.failedCount += 1
    },
    /** 队列排空：按是否有过失败结算为「已保存」或「保存失败」 */
    settle(): void {
      if (state.failedCount > 0) {
        state.phase = 'failed'
        return
      }
      state.phase = 'saved'
      clearTimeout(savedTimer)
      savedTimer = setTimeout(() => {
        if (state.phase === 'saved') state.phase = 'idle'
      }, SAVED_HOLD_MS)
    },
    /** 由持久化层登记重放失败改动的入口 */
    registerRetry(handler: (() => Promise<void>) | null): void {
      retryHandler = handler
    },
    /** 重新提交此前失败的改动；重放本身仍走同一个保存队列 */
    async retry(): Promise<void> {
      if (!retryHandler || state.phase === 'saving') return
      state.failedCount = 0
      state.phase = 'idle'
      try {
        await retryHandler()
      } catch {
        state.failedCount = 1
        state.phase = 'failed'
      }
    },
  }
}
