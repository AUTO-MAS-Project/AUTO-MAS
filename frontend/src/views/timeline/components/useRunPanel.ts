import { computed, reactive, ref, watch } from 'vue'
import { useTimelineContext, type PanelTab } from '../context'
import { isScheduled } from '../model/edit'
import { isAccepted, isBusy, isPlanned } from '../model/runRules'
import { focusRun, upcomingRun } from './runPanelModel'

/** 右上现在看的是谁、在哪一页；三个面板都从这里取。 */
export function useRunPanel() {
  const ctx = useTimelineContext()
  const narrow = ref(false)

  const selected = computed(() => {
    const { runKey, itemId, scriptId } = ctx.selection.value
    return ctx.current.value !== null || itemId !== null || scriptId !== null || runKey !== null
  })
  // 什么都没点过的时候看正在跑的
  const run = computed(() => {
    // 改了时间，原来选中的那一次就没了，看它的下一次
    if (selected.value) {
      return ctx.current.value ?? upcomingRun(ctx.selection.value.itemId, ctx.runs.value)
    }
    const first = ctx.live.value[0]
    return first ? focusRun(first.taskId, ctx.runs.value) : null
  })
  const item = computed(
    () => ctx.itemOf(run.value ? run.value.itemId : ctx.selection.value.itemId) ?? null
  )
  const queue = computed(() => {
    if (item.value) return ctx.queueOf(item.value.id) ?? null
    if (!run.value?.power) return null
    return ctx.plan.value.queues.find(entry => entry.id === run.value?.queueId) ?? null
  })
  const script = computed(() =>
    ctx.scriptOf(run.value?.scriptId ?? item.value?.scriptId ?? ctx.selection.value.scriptId)
  )
  const file = computed(() => run.value?.file ?? item.value?.file ?? null)
  const power = computed(() => run.value?.power ?? null)
  const empty = computed(() => !run.value && !item.value && !script.value)

  // 完成后的动作没有账号，没开始等就只有设置
  const hasAccounts = computed(() => !power.value || (!!run.value && !isPlanned(run.value)))
  const hasSettings = computed(() => queue.value !== null)
  const lastSide = ref<Exclude<PanelTab, 'log'>>('accounts')
  watch(
    ctx.tab,
    tab => {
      if (tab !== 'log') lastSide.value = tab
    },
    { immediate: true }
  )
  const side = computed(() => {
    if (lastSide.value === 'accounts' && !hasAccounts.value) return 'settings'
    if (lastSide.value === 'settings' && !hasSettings.value) return 'accounts'
    return lastSide.value
  })
  /** 窄的时候日志也是一页 */
  const pane = computed<PanelTab>(() =>
    narrow.value && ctx.tab.value === 'log' ? 'log' : side.value
  )

  const idle = computed(() => !run.value || isPlanned(run.value))
  const picking = computed(
    () =>
      ctx.picking.value &&
      side.value === 'accounts' &&
      (!!script.value || loose.value) &&
      !(run.value && isBusy(run.value))
  )
  /** 加进来还没排的脚本文件 */
  const loose = computed(
    () => !!file.value && !!queue.value && !run.value && !isScheduled(queue.value)
  )
  /** 关着机，等人开 */
  const waitBoot = computed(() => ctx.gaps.value.some(gap => gap.until === null))
  /** 这一轮已经开跑，改什么都从下一轮起；还在排队的不算 */
  const sealed = computed(() => !!run.value && isAccepted(run.value) && isBusy(run.value))

  return reactive({
    narrow,
    run,
    item,
    queue,
    script,
    file,
    power,
    empty,
    hasAccounts,
    hasSettings,
    side,
    pane,
    idle,
    picking,
    loose,
    waitBoot,
    sealed,
  })
}

export type RunPanelState = ReturnType<typeof useRunPanel>
