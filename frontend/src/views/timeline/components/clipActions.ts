import type { Component } from 'vue'
import {
  CaretRightFilled,
  CopyOutlined,
  DeleteOutlined,
  MinusOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  PushpinOutlined,
  ReloadOutlined,
  ScissorOutlined,
  StepForwardOutlined,
  StopOutlined,
} from '@ant-design/icons-vue'
import type { TimelineContext } from '../context'
import {
  duplicateItem,
  queueById,
  removeSlot,
  setPaused,
  setSlotOnce,
  splitSlot,
  staysManual,
} from '../model/edit'
import { dayOf } from '../model/clock'
import { waysToRun } from '../model/editBase'
import { isFile } from '../model/fileQueue'
import { isAccepted, isOver } from '../model/runRules'
import type { BlockView } from './blockModel'
import { useRemove } from './useRemove'
import type { RunText } from './useRunText'

export interface ClipAction {
  key: string
  icon: Component
  label: string
  danger?: boolean
  act(): void
}

/** 右键菜单下半：这一块现在能做的事。 */
export function clipActions(ctx: TimelineContext, text: RunText, block: BlockView): ClipAction[] {
  const { t, slotText, shortDate, editContext } = text
  const { remove, notice } = useRemove(ctx, text)
  const { run } = block
  const { taskId, waitingId, itemId, scriptId, queueId, power, slotId } = run
  const queue = queueId === null ? null : queueById(ctx.plan.value, queueId)
  const item = ctx.itemOf(itemId)
  const planned = run.state === 'plan'
  const actions: ClipAction[] = []
  const add = (key: string, icon: Component, label: string, act: () => void, danger = false) =>
    actions.push({ key, icon, label, act, danger })

  const start = (users: string[] | null) => {
    if (scriptId !== null) void ctx.start(scriptId, users)
  }

  if (!isOver(run) && power !== null && (run.state === 'running' || run.state === 'waiting')) {
    add('cancel', StopOutlined, t('core.common.cancel'), () => void ctx.setPowerOnce(null), true)
  } else if (isAccepted(run) && !isOver(run) && taskId !== null) {
    const single = run.state === 'running' ? 'stop' : 'dropWait'
    const label = t(`core.timeline.panel.${run.count > 1 ? 'stopQueue' : single}`)
    add('stop', StopOutlined, label, () => void ctx.stop(taskId), true)
  } else if (waitingId !== null) {
    // 到点来的只是这一次不跑，排好的时间不变；手动点的就是不要了
    const label = t(
      `core.${run.trigger === 'manual' ? 'common.cancel' : 'timeline.panel.skipOnce'}`
    )
    add('drop', StopOutlined, label, () => void ctx.dropWaiting(waitingId), true)
  }
  if (isOver(run) && scriptId !== null) {
    add('rerun', ReloadOutlined, t('core.timeline.panel.again'), () => start(run.users))
  }

  if (planned && item && queue) {
    const rest = queue.items.length - queue.items.indexOf(item)
    // 脚本文件单独跑不了，只能带着它后面的一起
    if (!isFile(item) || queue.items.length === 1) {
      add('run', CaretRightFilled, t('core.timeline.panel.runNow'), () =>
        isFile(item) ? void ctx.startFrom(item.id) : start(item.users)
      )
    }
    if (rest > 1) {
      const label = t('core.timeline.menu.runFrom', { count: rest })
      add('runFrom', StepForwardOutlined, label, () => void ctx.startFrom(item.id))
    }
    add('copy', CopyOutlined, t('core.timeline.menu.duplicate'), () =>
      ctx.edit(plan => duplicateItem(plan, item.id, editContext()).plan)
    )
  }
  const slot = queue?.slots.find(({ id, enabled }) => enabled && id === slotId)
  // 贴在队列后面的动作跟着队列走
  if (planned && queue && slot && !(power !== null && queue.items.length)) {
    const day = slot.once === null ? dayOf(run.occurrence) : null
    const label =
      day === null
        ? t('core.timeline.menu.daily')
        : t('core.timeline.menu.once', { date: shortDate(day) })
    add('once', PushpinOutlined, label, () => {
      ctx.edit(plan => setSlotOnce(plan, queue.id, slot.id, day, editContext()))
      if (day !== null && staysManual(ctx.plan.value, queue)) {
        notice(t('core.timeline.set.onceKept'))
      }
    })
  }
  if (planned && queue && slot && waysToRun(queue) > 1) {
    const time = slotText(slot)
    if (power === null) {
      add('split', ScissorOutlined, t('core.timeline.menu.splitTime', { time }), () => {
        ctx.edit(plan => splitSlot(plan, queue.id, slot.id, editContext()).plan)
        notice(t('core.timeline.toast.split'))
      })
    }
    add('dropTime', MinusOutlined, t('core.timeline.menu.dropTime', { time }), () =>
      ctx.edit(plan => removeSlot(plan, queue.id, slot.id))
    )
  }
  // 单独一块不叫队列；贴在队列后面的动作跟着队列走，不单独停用
  if (planned && queue && !(power !== null && queue.items.length)) {
    const verb = queue.paused ? 'enable' : 'disable'
    const label = t(`core.timeline.menu.${verb}${queue.items.length > 1 ? 'Queue' : ''}`)
    const icon = queue.paused ? PlayCircleOutlined : PauseCircleOutlined
    add('pause', icon, label, () => ctx.edit(plan => setPaused(plan, queue.id, !queue.paused)))
  }
  const owned = item !== undefined || (power !== null && queue !== null)
  if (owned && !isOver(run)) {
    add('remove', DeleteOutlined, t('core.timeline.panel.remove'), () => remove(run), true)
  }
  return actions
}
