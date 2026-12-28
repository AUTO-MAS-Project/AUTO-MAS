import { nextTick } from 'vue'
import type { TimelineContext } from '../context'
import { gapOf, moveSlot, setGap, setLoop } from '../model/edit'
import { leadOf } from '../model/fileQueue'
import type { TimelineRun } from '../model/types'
import type { BlockView } from './blockModel'
import type { BoardView } from './useBoardView'
import { useRemove } from './useRemove'
import type { RunText } from './useRunText'

/** 方向键一下挪几分钟 */
const NUDGE = 5

const FIELDS = 'input, textarea, [contenteditable]'
const DIALOG = '[role="dialog"]'

/** 键盘：撤销、重做、吸附、删除是整页的；选中、挪动要先把焦点放在块上。 */
export function useBoardKeys(
  ctx: TimelineContext,
  view: BoardView,
  text: RunText,
  select: (block: BlockView) => void
) {
  const { remove } = useRemove(ctx, text)

  /** 光标进到框里时里面写着什么 */
  let entered: string | null = null
  const onFocus = ({ target }: FocusEvent) => {
    entered = target instanceof HTMLInputElement ? target.value : null
  }

  /** 正在里面打字的，撤销的是字；下拉的只读框、进来还没改过字的，撤销的是上一步安排。 */
  function isTyping(target: HTMLElement): boolean {
    if (!(target instanceof HTMLInputElement)) return !!target.closest(FIELDS)
    return !target.readOnly && target.value !== entered
  }

  function onKey(event: KeyboardEvent) {
    const target = event.target as HTMLElement
    const key = event.key.toLowerCase()
    const command = event.ctrlKey || event.metaKey
    const redo = key === 'y' || (key === 'z' && event.shiftKey)
    if (command && (redo || key === 'z')) {
      if (isTyping(target) || target.closest(`${DIALOG}:not(.timeline-clip-menu)`)) return
      event.preventDefault()
      if (redo) ctx.redo()
      else ctx.undo()
      // 光标在里面的框不跟着安排变，离开才看得到撤销后的数
      if (target instanceof HTMLInputElement && !target.readOnly) target.blur()
      return
    }
    if (target.closest(`${FIELDS}, ${DIALOG}`)) return
    if (key === 's' && !command && !event.altKey) view.snap.value = !view.snap.value
    else if (key === 'delete') {
      const run = ctx.current.value
      if (run?.state !== 'plan' || ctx.picking.value) return
      remove(run)
    } else return
    event.preventDefault()
  }

  /**
   * 挪代表整条的那一块：循环的挪下次，间隔不变；定时的挪那一个时间；
   * 隔几分钟接上的没有自己的时间，挪的是隔几分钟。粘在后面的跟着走，不单独挪。
   */
  function nudge(run: TimelineRun, step: number) {
    const { queueId } = run
    const queue = ctx.plan.value.queues.find(({ id }) => id === queueId)
    if (!queue || (run.power === null && leadOf(queue.items)?.id !== run.itemId)) return
    const slot = queue.slots.find(({ id }) => id === run.slotId)
    let moved = run.due + step
    if (queue.follow && !slot) {
      const [first] = queue.items
      const gap = gapOf(ctx.plan.value, first.id)
      if (!gap || gap + step < 1) return
      ctx.edit(plan => setGap(plan, first.id, gap + step, text.editContext()), `nudge:${queue.id}`)
    } else if (queue.loop && run.trigger === 'cycle') {
      const dues = ctx.runs.value
        .filter(other => other.queueId === queueId && other.trigger === 'cycle')
        .filter(other => other.state === 'plan')
        .map(({ occurrence }) => occurrence)
      const next = Math.floor(Math.min(...dues)) + step
      if (next <= ctx.now.value) return
      ctx.edit(plan => setLoop(plan, queue.id, { next }, text.editContext()), `nudge:${queue.id}`)
    } else if (slot) {
      moved = Math.floor(run.occurrence) + step
      if (moved <= ctx.now.value) return
      ctx.edit(
        plan => moveSlot(plan, queue.id, slot.id, moved, run.occurrence),
        `nudge:${queue.id}`
      )
    } else return
    // 时刻变了就是新的一次，选中跟过去，才能接着按
    void nextTick(() => {
      const off = (other: TimelineRun) => Math.abs(other.due - moved)
      const [next] = ctx.runs.value
        .filter(other => other.state === 'plan' && other.queueId === queueId)
        .filter(other => other.itemId === run.itemId && other.power === run.power)
        .sort((a, b) => off(a) - off(b))
      if (next) ctx.selectRun(next)
    })
  }

  function onBlockKey(event: KeyboardEvent, block: BlockView) {
    if (event.key === 'Enter' || event.key === ' ') select(block)
    else if ((event.key === 'ArrowLeft' || event.key === 'ArrowRight') && block.draggable) {
      nudge(block.run, event.key === 'ArrowLeft' ? -NUDGE : NUDGE)
    } else if (event.key === 'Delete') {
      // 焦点在这一块上，删的就是它，不是选中的那块
      event.stopPropagation()
      if (block.run.state === 'plan') remove(block.run)
    } else return
    event.preventDefault()
  }

  function listen(on: boolean) {
    window.removeEventListener('focusin', onFocus)
    window.removeEventListener('keydown', onKey)
    if (!on) return
    window.addEventListener('focusin', onFocus)
    window.addEventListener('keydown', onKey)
  }

  return { onBlockKey, listen }
}
