import { message } from 'ant-design-vue'
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { computed, ref } from 'vue'
import type { PlanEdit, TimelineContext } from '../context'
import { createContext, createPlan, file } from '../model/editFixtures'
import { useRemove } from './useRemove'

vi.mock('ant-design-vue', () => ({ message: { success: vi.fn(), destroy: vi.fn() } }))
afterEach(() => vi.clearAllMocks())

function setup(change: PlanEdit = plan => plan) {
  const step = ref(0)
  const plan = ref(change(createPlan()))
  const edit = (next: PlanEdit) => {
    plan.value = next(plan.value)
    step.value++
  }
  const ctx = { plan: computed(() => plan.value), editStep: computed(() => step.value), edit }
  return useRemove(ctx as unknown as TimelineContext, {
    t: ((key: string) => key) as never,
    targetName: ({ scriptId }) => scriptId ?? '',
    powerName: String,
    editContext: () => createContext(),
  })
}
const target = (id: string) => ({
  itemId: id,
  queueId: id,
  power: null,
  scriptId: id,
  file: null,
})

describe('移除以后的提示', () => {
  it('动作跟着最后一块走的才说；后面还有运行后脚本的，动作留着', () => {
    const vnodeText = () => JSON.stringify(vi.mocked(message.success).mock.lastCall)
    setup().remove(target('ef'))
    expect(vnodeText()).toContain('removedWith')
    setup(plan => ({
      ...plan,
      queues: plan.queues.map(queue =>
        queue.id === 'ef' ? { ...queue, items: [...queue.items, file('ef', 'after')] } : queue
      ),
    })).remove(target('ef'))
    expect(vnodeText()).not.toContain('removedWith')
  })

  it('带的「撤销」只对这一步有效，再有新的改动就收掉', () => {
    const { remove } = setup()
    remove(target('gi'))
    expect(message.destroy).not.toHaveBeenCalled()
    const [{ key }] = vi.mocked(message.success).mock.calls[0] as unknown as [{ key: string }]
    remove(target('zz'))
    expect(vi.mocked(message.destroy).mock.calls).toEqual([[key]])
  })
})
