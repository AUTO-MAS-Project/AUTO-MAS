import { useTimelineContext } from '../context'
import type { EditContext } from '../model/edit'
import type { TimelinePlan } from '../model/types'
import { useTimelineWords } from './useTimelineWords'

let sequence = 0
/** 只在写回之前用，写回后换成后端给的 */
const createId = () => `new-${Date.now()}-${++sequence}`

type Change = (plan: TimelinePlan, edit: EditContext) => TimelinePlan

/** 组件里改安排：每次改之前拼好编辑要的外部信息。 */
export function useTimelineEdit() {
  const ctx = useTimelineContext()
  const { targetName } = useTimelineWords()

  const editContext = (newId: () => string = createId): EditContext => ({
    now: ctx.now.value,
    newId,
    nameOf: targetName,
  })
  const edit = (change: Change, key?: string) => ctx.edit(plan => change(plan, editContext()), key)

  return { edit, editContext, createId }
}
