import { nextTick, onScopeDispose, watch, type Ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  readQueueQuery,
  timelineRoute,
  type QueueFocus,
} from '@/views/scheduler/timeline/timelineLinks'

/** 定位后目标区域高亮的时长，提示用户落在了哪一块。 */
const FLASH_MS = 1600
const FLASH_CLASS = 'queue-focus-flash'

/**
 * 调度队列页与时间轴互跳：地址里带 queue 时优先选中该队列，带 focus 时读完队列后
 * 滚到对应区域并短暂高亮（trigger 触发设置、time 定时表、cycle 循环设置；后两者
 * 开关关着不显示时退回触发设置）；也提供跳回时间轴并定位当前队列的入口。
 */
export function useQueueRouteFocus(options: {
  queueIds: () => string[]
  activeQueueId: Ref<string>
  switchQueue: (queueId: string) => unknown
  /** 找到页面上的设置区域（各区域根元素带 data-queue-focus）；测试里可替换。 */
  findSection?: (focus: QueueFocus) => Element | null
}) {
  const findSection =
    options.findSection ??
    ((focus: QueueFocus) => document.querySelector(`[data-queue-focus="${focus}"]`))
  const route = useRoute()
  const router = useRouter()
  // 只对地址里指定的那个队列定位一次；队列不存在（如已删除）时不滚动。
  let pending = readQueueQuery(route.query)

  /** 首次选中队列时用：地址里的队列存在就选它，否则交给调用方的默认值。 */
  function preferredQueueId(): string | null {
    const { queueId } = readQueueQuery(route.query)
    return queueId && options.queueIds().includes(queueId) ? queueId : null
  }

  let flashed: Element | null = null
  let flashTimer: ReturnType<typeof setTimeout> | undefined
  function clearFlash() {
    clearTimeout(flashTimer)
    flashed?.classList.remove(FLASH_CLASS)
    flashed = null
  }

  /** 队列内容读回后调用；只滚一次，之后切换队列不再滚动。 */
  async function applyFocus() {
    const { queueId, focus } = pending
    pending = { queueId: null, focus: null }
    if (!focus || queueId !== options.activeQueueId.value) return
    await nextTick()
    // 定时表 / 循环设置在开关关着时不显示，退回触发设置
    const section = findSection(focus) ?? findSection('trigger')
    if (!section) return
    section.scrollIntoView({ block: 'start', behavior: 'smooth' })
    clearFlash()
    flashed = section
    section.classList.add(FLASH_CLASS)
    flashTimer = setTimeout(clearFlash, FLASH_MS)
  }
  onScopeDispose(clearFlash)

  // 页面开着时地址里的队列变了（如从时间轴再跳一次）：切过去并按需定位。
  watch(
    () => route.query,
    query => {
      if (route.path !== '/queue') return
      const target = readQueueQuery(query)
      if (!target.queueId || !options.queueIds().includes(target.queueId)) return
      pending = target
      if (target.queueId === options.activeQueueId.value) void applyFocus()
      else void Promise.resolve(options.switchQueue(target.queueId)).then(applyFocus)
    }
  )

  function openTimeline() {
    void router.push(timelineRoute(options.activeQueueId.value || undefined))
  }

  return { preferredQueueId, applyFocus, openTimeline }
}
