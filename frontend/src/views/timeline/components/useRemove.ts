import { h, watch } from 'vue'
import { message } from 'ant-design-vue'
import type { TimelineContext } from '../context'
import { queueById, queueOf, removeItem, setPower } from '../model/edit'
import type { TimelineRun } from '../model/types'
import type { RunText } from './useRunText'

/** 能撤回的提示多留一会儿 */
const UNDO_SECONDS = 5

/** 移除哪一块；停用的、停下的没有哪一次，只有项。 */
export type Removable = Pick<TimelineRun, 'itemId' | 'queueId' | 'power' | 'scriptId' | 'file'>

/** 移除一块，提示里带「撤销」。 */
export function useRemove(
  ctx: TimelineContext,
  text: Pick<RunText, 't' | 'targetName' | 'powerName' | 'editContext'>
) {
  const { t } = text

  /** 改完说一句，后面跟个「撤销」。它撤的是最近一步，再有新的改动就收掉。 */
  function notice(content: string) {
    const key = `timeline-undo-${Date.now()}`
    watch(ctx.editStep, () => message.destroy(key), { once: true, flush: 'sync' })
    void message.success({
      key,
      duration: UNDO_SECONDS,
      content: h('span', [
        content,
        h(
          'a',
          { role: 'button', style: { marginInlineStart: '12px' }, onClick: ctx.undo },
          t('core.timeline.bar.undo')
        ),
      ]),
    })
  }

  function remove(run: Removable) {
    const { itemId, queueId, power } = run
    const name = text.targetName(run)
    if (power !== null) {
      if (queueId === null) return
      ctx.edit(plan => setPower(plan, queueId, null))
      return notice(t('core.timeline.toast.removed', { name }))
    }
    if (itemId === null) return
    const old = queueOf(ctx.plan.value, itemId)
    ctx.edit(plan => removeItem(plan, itemId, text.editContext()))
    // 最后一块带着动作走，但后面还有运行后脚本的不带，看改完还在不在
    const gone = old?.power && !queueById(ctx.plan.value, old.id)?.power ? old.power : null
    notice(
      gone
        ? t('core.timeline.toast.removedWith', { name, action: text.powerName(gone) })
        : t('core.timeline.toast.removed', { name })
    )
  }

  return { remove, notice }
}
