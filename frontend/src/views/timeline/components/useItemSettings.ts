import { computed } from 'vue'
import { PowerSignal } from '@/api'
import { POWER_ACTION_LABEL_KEY } from '@/views/scheduler/schedulerConstants'
import { useTimelineContext } from '../context'
import { isDesk } from '../engine/desks'
import { DAY, minuteOfDay } from '../model/clock'
import {
  addSlot,
  dragGroup,
  gapOf,
  isScheduled,
  joinTargets,
  moveItems,
  parseMinute,
  parseMinutes,
  previousItem,
  queueOf,
  setEstimate,
  setGap,
  setLoop,
  setPower,
  setSlotOnce,
  setSlots,
  setUsers,
  staysManual,
  tailGroup,
  toLane,
} from '../model/edit'
import { triggerCount, updateQueue } from '../model/editBase'
import { isFile, leadOf } from '../model/fileQueue'
import { enabledUsers, estimateFor, estimateOf, isPlanned } from '../model/runRules'
import type {
  DayIndex,
  TimelineItem,
  TimelineLoop,
  TimelinePlan,
  TimelineRun,
} from '../model/types'
import { defaultJoin, nextHalfHour } from './runPanelModel'
import type { RunPanelState } from './useRunPanel'
import { useTimelineEdit } from './useTimelineEdit'
import { useTimelineWords } from './useTimelineWords'

export type RunMode = 'once' | 'loop'

/** 填的不是数就不改。 */
const wholeNumber = (text: string): number | null =>
  /^\d+$/.test(text.trim()) ? Number(text) : null

/** 设置页要显示的和能改的；右边的面板换了一块，这里全跟着换。 */
export function useItemSettings(panel: RunPanelState) {
  const ctx = useTimelineContext()
  const { t, laneName } = useTimelineWords()
  const { edit } = useTimelineEdit()

  const queue = computed(() => panel.queue!)
  /** 只看完成后的动作时没有块 */
  const item = computed<TimelineItem | null>(() => (panel.power ? null : panel.item))
  const isLead = computed(() => !!item.value && leadOf(queue.value.items)?.id === item.value.id)
  /** 整条几点跑摆在主角上 */
  const hasTriggers = computed(() => isLead.value && !queue.value.follow)
  /** 旧页面里能给接在后面的再加时间，两样都算数 */
  const hasExtra = computed(
    () => isLead.value && !!queue.value.follow && triggerCount(queue.value) > 0
  )
  /** 粘着的脚本文件，整条的设置去主角那里改 */
  const isGlued = computed(() => !!item.value?.file && queue.value.items.length > 1)
  /** 粘在整条最前面的脚本文件，写它排在谁前面 */
  const ahead = computed(() =>
    !isLead.value && !queue.value.follow && queue.value.items[0]?.id === item.value?.id
      ? (queue.value.items[1] ?? null)
      : null
  )
  const slots = computed(() => queue.value.slots.filter(slot => slot.enabled))
  /** 现在画在几点；没画的按现在算 */
  const drawnAt = computed(() => panel.run?.start ?? panel.run?.due ?? ctx.now.value)

  /** 改了时间就是新的一次：选中的跟到最近的那一场上，不在画面里就滚过去。 */
  function retime(change: Parameters<typeof edit>[0], slotId?: string) {
    const { run } = panel
    edit(change)
    if (run && !isPlanned(run)) return
    if (run && slotId === run.slotId && ctx.selection.value.source === 'board') {
      const off = (other: TimelineRun) => Math.abs(other.due - run.due)
      const [near] = ctx.runs.value
        .filter(other => other.state === 'plan' && other.slotId === slotId)
        .filter(other => other.itemId === run.itemId && other.power === run.power)
        .sort((a, b) => off(a) - off(b))
      if (near) ctx.selectRun(near)
    }
    ctx.revealCurrent()
  }

  // ---- 怎么跑
  const mode = computed<RunMode>(() => (queue.value.loop ? 'loop' : 'once'))
  const modes = computed(() => [
    { value: 'once', label: t('core.timeline.set.mode.once') },
    { value: 'loop', label: t('core.timeline.set.mode.loop') },
  ])
  const nextCycle = computed(
    () =>
      ctx.runs.value.find(
        run =>
          run.queueId === queue.value.id &&
          run.trigger === 'cycle' &&
          isPlanned(run) &&
          run.occurrence > ctx.now.value
      )?.occurrence ?? null
  )

  function setMode(next: RunMode) {
    if (next === mode.value) return
    const due = nextCycle.value
    edit((plan, context) =>
      setLoop(plan, queue.value.id, next === 'loop' ? {} : null, context, due)
    )
  }
  const setEvery = (text: string) => {
    const every = wholeNumber(text)
    if (every) edit((plan, context) => setLoop(plan, queue.value.id, { every }, context), 'every')
  }
  const anchors = computed(() => [
    { value: 'start', label: t('core.queue.cycle.anchorStart') },
    { value: 'finish', label: t('core.queue.cycle.anchorFinish') },
  ])
  const setAnchor = (anchor: TimelineLoop['anchor']) =>
    edit((plan, context) => setLoop(plan, queue.value.id, { anchor }, context))
  function setNext(text: string) {
    const minute = parseMinute(text)
    if (minute === null) return
    const now = ctx.now.value
    const today = now - minuteOfDay(now) + minute
    const next = today > now ? today : today + DAY
    retime((plan, context) => setLoop(plan, queue.value.id, { next }, context))
  }

  // ---- 什么时候开始
  /** 主角带着整条走，别的带着后面的走 */
  const groupOf = (plan: TimelinePlan) =>
    (isLead.value ? dragGroup : tailGroup)(plan, item.value!.id)
  const targets = computed(() => {
    if (!item.value) return []
    const own = groupOf(ctx.plan.value)
    // 没排的脚本文件不会跑，接在它后面就永远等不到
    return joinTargets(ctx.plan.value, item.value.id).filter(
      ({ id }) => !own.includes(id) && isScheduled(queueOf(ctx.plan.value, id)!)
    )
  })
  const before = computed(() =>
    item.value && !hasTriggers.value ? previousItem(ctx.plan.value, item.value.id) : null
  )
  /** 和前面那块隔几分钟；最前面的脚本文件改的是它和后面那块之间的 */
  const gap = computed(() => {
    const later = ahead.value ?? (before.value && item.value)
    return later && (gapOf(ctx.plan.value, later.id) ?? 0)
  })
  function setGapTo(text: string) {
    const minutes = wholeNumber(text)
    const later = ahead.value ?? item.value
    if (minutes === null || !later) return
    edit((plan, context) => setGap(plan, later.id, minutes, context), 'gap')
  }
  const joinTo = (itemId: string) =>
    retime((plan, context) => {
      const target = { kind: 'after' as const, itemId, gap: gap.value ?? 0 }
      return moveItems(plan, groupOf(plan), target, {}, context).plan
    })
  const suggested = computed(() =>
    item.value ? defaultJoin(item.value, drawnAt.value, targets.value, ctx.runs.value) : null
  )
  function setStart(kind: 'at' | 'after') {
    const target = item.value
    if (!target || (kind === 'at') === hasTriggers.value) return
    if (kind === 'after') {
      if (suggested.value) joinTo(suggested.value.id)
      return
    }
    // 本来就有自己的时间，照它跑就行
    if (hasExtra.value) {
      return retime(plan => updateQueue(plan, queue.value.id, old => ({ ...old, follow: null })))
    }
    const minute = Math.ceil(drawnAt.value / 5) * 5
    retime((plan, context) => {
      const group = groupOf(plan)
      // 脚本文件后面跟着托管的，托管留在原来那一行
      const { lane } = leadOf(queue.value.items.filter(({ id }) => group.includes(id))) ?? target
      return moveItems(plan, group, { kind: 'at', lane, minute }, {}, context).plan
    })
  }
  const setTimes = (slotId: string, text: string) => {
    const minutes = parseMinutes(text)
    if (minutes.length)
      retime((plan, context) => setSlots(plan, queue.value.id, slotId, minutes, context), slotId)
  }
  function addTime() {
    if (isScheduled(queue.value)) {
      return edit((plan, context) => addSlot(plan, queue.value.id, context, drawnAt.value))
    }
    const base = nextHalfHour(ctx.now.value) - DAY / 2
    retime((plan, context) => addSlot(plan, queue.value.id, context, base))
  }
  const setOnce = (slotId: string, day: DayIndex | null) =>
    retime((plan, context) => setSlotOnce(plan, queue.value.id, slotId, day, context), slotId)
  const keptAfterOnce = computed(() => staysManual(ctx.plan.value, queue.value))

  // ---- 完成后
  const powers = computed(() =>
    Object.values(PowerSignal).map(value => ({ value, label: t(POWER_ACTION_LABEL_KEY[value]) }))
  )
  const chooseEnd = (signal: PowerSignal) =>
    edit(plan => setPower(plan, queue.value.id, signal === PowerSignal.NO_ACTION ? null : signal))
  const setDelay = (text: string) => {
    const delay = wholeNumber(text)
    if (delay) edit(plan => setPower(plan, queue.value.id, queue.value.power, delay), 'delay')
  }

  // ---- 只管这一项
  const script = computed(() => panel.script)
  const fileOf = (path: string) => ctx.files.value.find(file => file.path === path)?.estimate
  const fromHistory = computed(() => {
    if (item.value?.file) return fileOf(item.value.file) ?? null
    return script.value ? estimateFor(script.value, item.value?.users ?? null) : null
  })
  const minutesOf = (target: TimelineItem) => estimateOf(target, { scriptOf: ctx.scriptOf, fileOf })
  const estimate = computed(() => (item.value ? minutesOf(item.value) : 0))
  /** 到点就再来一轮，不看上一轮；桌面上的会排队、并成一次，不会越积越多 */
  const pilesUp = computed(() => {
    const { loop, items } = queue.value
    if (loop?.anchor !== 'start' || items.some(({ lane }) => isDesk(lane))) return false
    return items.reduce((sum, entry) => sum + minutesOf(entry), 0) > loop.every
  })
  const setMinutes = (text: string) => {
    const minutes = wholeNumber(text)
    if (minutes) edit(plan => setEstimate(plan, item.value!.id, minutes), 'estimate')
  }

  const lanes = computed(() => {
    const target = item.value
    if (!target) return []
    return ctx.lanes.value
      .map(lane => lane.id)
      .filter(id => script.value?.lanes.includes(id))
      .map(value => ({ value, label: laneName(value) }))
  })
  /** 选了模拟器的只有那一台，要换去托管管理里改 */
  const locked = computed(() => !!item.value?.lane.startsWith('emu:'))
  const setLane = (lane: string) => {
    const { id } = item.value!
    edit((plan, context) => toLane(plan, id, lane, drawnAt.value, context))
  }

  // 每个时间自己能选哪几天，整条队列又只有这一块的，不用再摆一排星期
  const needDays = computed(() => {
    const target = item.value
    if (!target || isFile(target)) return false
    const alone = hasTriggers.value && mode.value === 'once' && queue.value.items.length === 1
    return !(alone && target.days.every(Boolean))
  })
  // 选过以后才停用的账号还留在这一块里，不能因为改了别的就把它丢掉
  const choosable = computed(() => {
    const kept = item.value?.users ?? []
    const enabled = script.value ? enabledUsers(script.value) : []
    return (script.value?.users ?? [])
      .map(user => user.id)
      .filter(id => enabled.includes(id) || kept.includes(id))
  })
  const userOn = (id: string) =>
    choosable.value.includes(id) && (item.value?.users?.includes(id) ?? true)
  function toggleUser(id: string) {
    const all = choosable.value
    const users = all.filter(user => userOn(user) !== (user === id))
    edit(plan => setUsers(plan, item.value!.id, users, all))
  }

  return {
    ctx,
    edit,
    queue,
    item,
    hasTriggers,
    hasExtra,
    isGlued,
    ahead,
    slots,
    mode,
    modes,
    anchors,
    pilesUp,
    nextCycle,
    setAnchor,
    setMode,
    setEvery,
    setNext,
    targets,
    before,
    gap,
    setGapTo,
    suggested,
    joinTo,
    setStart,
    setTimes,
    addTime,
    setOnce,
    keptAfterOnce,
    powers,
    chooseEnd,
    setDelay,
    fromHistory,
    estimate,
    setMinutes,
    lanes,
    locked,
    setLane,
    needDays,
    choosable,
    userOn,
    toggleUser,
  }
}
