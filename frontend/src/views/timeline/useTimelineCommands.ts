import { message } from 'ant-design-vue'
import { computed, onScopeDispose, ref, shallowRef, watch, type ComputedRef } from 'vue'
import { PowerSignal, Service, TaskMode, type TimelineStartIn } from '@/api'
import { useAppLifecycle } from '@/composables/useAppLifecycle'
import { useTaskApi } from '@/composables/useTaskApi'
import { registerAcceptedTask } from '@/composables/useTaskRuntimeState'
import { translate as t } from '@/i18n'
import { onConnected } from '@/services/websocket/connection'
import { subscribe, unsubscribe } from '@/services/websocket/subscriptions'
import { WS_ID_MAIN, WS_POWER_SIGN_UPDATED } from '@/services/websocket/types'
import { POWER_ACTION_LABEL_KEY } from '@/views/scheduler/schedulerConstants'
import { isFile } from './model/fileQueue'
import { enabledUsers, isBusy } from './model/runRules'
import { partsOf } from './model/queueParts'
import type { TimelinePlan, TimelineRun, TimelineScript } from './model/types'
import { observeStart } from './queueAnalytics'
import { cancelWaiting, setPower, startTasks } from './timelineApi'

export interface CommandOptions {
  plan: ComputedRef<TimelinePlan>
  runs: ComputedRef<TimelineRun[]>
  scriptOf(id: string | null): TimelineScript | undefined
  /** 重读在跑的、在排队的：排队的变了，运行状态不会动 */
  refreshLive(): void
}

type Tasks = TimelineStartIn['tasks']
type Children = NonNullable<Tasks[string]['children']>

/** 请求树的键必须从 0 连续；一个都没有时不能发，空的等于全部。 */
const numbered = (uids: readonly string[]): Children =>
  Object.fromEntries(uids.map((uid, index) => [String(index), { uid }]))

const fail = (error: unknown) =>
  message.error(error instanceof Error ? error.message : String(error))

/** 开始、停止、都跑完做什么。页面自己不直接请求接口，都走这里。 */
export function useTimelineCommands({ plan, runs, scriptOf, refreshLive }: CommandOptions) {
  const { stopTask } = useTaskApi()
  const { powerCountdown, cancelPowerCountdown } = useAppLifecycle()
  const stopping = shallowRef<ReadonlySet<string>>(new Set())

  /** 交回受理的任务，taskId 为 null 是桌面上有人在跑、先排着；没开成交回 null */
  async function run(root: Tasks[string]): Promise<{ taskId: string | null } | null> {
    const tasks: Tasks = { '0': root }
    try {
      const taskId = await observeStart(tasks, () => startTasks(tasks))
      if (taskId) registerAcceptedTask(taskId, TaskMode.AUTO_PROXY)
      else refreshLive()
      return { taskId }
    } catch (error) {
      fail(error)
      return null
    }
  }

  /** 在哪一行跑看托管自己的设置，不能临时换。 */
  async function start(scriptId: string, userIds: string[] | null) {
    const script = scriptOf(scriptId)
    if (!script) return null
    // 账号要按托管里的先后发，顺序不对后端不认
    const users = enabledUsers(script).filter(id => userIds?.includes(id))
    // 不带账号发过去，后端当成全部
    if (userIds && !users.length) {
      message.warning(t('core.timeline.toast.noUsers'))
      return null
    }
    const node = users.length ? { uid: scriptId, children: numbered(users) } : { uid: scriptId }
    return run({ uid: '-', children: { '0': node } })
  }

  /** 夹着脚本文件的，从它所在的那一段开始；后面几段跑完前一段自己会接上。 */
  async function startFrom(itemId: string) {
    const queue = plan.value.queues
      .flatMap(partsOf)
      .find(entry => entry.items.some(item => item.id === itemId))
    if (!queue) return null
    const at = queue.items.findIndex(item => item.id === itemId)
    const rest = queue.items.slice(at).flatMap(item => (isFile(item) ? [] : item.id))
    const whole = queue.items.slice(0, at).every(isFile)
    // 运行后脚本单独跑不了：不带托管发过去，等于整条都跑
    if (!whole && !rest.length) return null
    return run(whole ? { uid: queue.id } : { uid: queue.id, children: numbered(rest) })
  }

  /** 在排队的这一次不跑了，排好的时间不变。 */
  async function dropWaiting(waitingId: string) {
    try {
      await cancelWaiting(waitingId)
    } catch (error) {
      fail(error)
    }
    refreshLive()
  }

  async function stop(taskId: string) {
    if (stopping.value.has(taskId)) return
    stopping.value = new Set(stopping.value).add(taskId)
    try {
      await stopTask(taskId, { source: 'scheduler' })
    } catch (error) {
      fail(error)
    } finally {
      stopping.value = new Set([...stopping.value].filter(id => id !== taskId))
    }
  }

  const busyOn = (laneId: string) =>
    runs.value.filter(entry => entry.lane === laneId && isBusy(entry))

  /** 停这一行会不会把别的行上的也停掉。同一轮里还没受理的也算：前面的停了，它们就不跑了。 */
  function stopsOthers(laneId: string): boolean {
    const own = new Set(busyOn(laneId).map(entry => entry.round))
    return runs.value.some(
      entry =>
        entry.lane !== laneId && own.has(entry.round) && (isBusy(entry) || entry.state === 'plan')
    )
  }

  /** 这一行在忙的都停：跑着的、等着的；一条旧队列跨几行时，停它就是停整条。 */
  async function stopLane(laneId: string) {
    const busy = busyOn(laneId)
    // 登记着的动作不会跟着停，留着的话下一次有任务跑完就执行了
    if (busy.some(entry => entry.power !== null && entry.state !== 'next')) await setPowerOnce(null)
    const tasks = new Set(busy.flatMap(entry => entry.taskId ?? []))
    const queued = new Set(busy.flatMap(entry => entry.waitingId ?? []))
    await Promise.all([...[...tasks].map(stop), ...[...queued].map(dropWaiting)])
  }

  async function stopAll() {
    try {
      const response = await Service.stopTaskApiDispatchStopPost({ taskId: 'ALL' })
      if (response.code !== 200) throw new Error(response.message)
    } catch (error) {
      fail(error)
    }
    refreshLive()
  }

  const signal = ref<string>(PowerSignal.NO_ACTION)
  const refreshPower = async () => {
    const response = await Service.getPowerApiDispatchGetPowerPost().catch(() => null)
    if (response?.code === 200) signal.value = response.signal
  }
  void refreshPower()
  const subscription = subscribe({ id: WS_ID_MAIN, type: WS_POWER_SIGN_UPDATED }, () => {
    void refreshPower()
  })
  const offConnected = onConnected(refreshPower)
  // 倒计时走完，动作做没做都已经用掉了；睡眠醒来软件还在，不重读会一直当它还没做
  watch(powerCountdown, countdown => countdown === null && void refreshPower())
  window.addEventListener('power-state-changed', refreshPower)
  onScopeDispose(() => {
    unsubscribe(subscription)
    offConnected()
    window.removeEventListener('power-state-changed', refreshPower)
  })

  async function setPowerOnce(next: string | null) {
    try {
      if (next === null && powerCountdown.value) await cancelPowerCountdown()
      else {
        const action = (next ?? PowerSignal.NO_ACTION) as PowerSignal
        await setPower(action)
        if (next) {
          const named = { action: t(POWER_ACTION_LABEL_KEY[action]) }
          message.success(t('core.timeline.drag.powerOnce', named))
        }
      }
    } catch (error) {
      fail(error)
    }
    await refreshPower()
  }

  return {
    start,
    startFrom,
    dropWaiting,
    stop,
    stopLane,
    stopsOthers,
    stopAll,
    stopping: computed(() => stopping.value),
    setPowerOnce,
    powerOnce: computed(() => (signal.value === PowerSignal.NO_ACTION ? null : signal.value)),
  }
}
