// @vitest-environment vue-client
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { effectScope, nextTick, reactive, ref } from 'vue'
import type { QueueFocus } from '@/views/scheduler/timeline/timelineLinks'
import { useQueueRouteFocus } from './useQueueRouteFocus'

const route = reactive({ path: '/queue', query: {} as Record<string, string> })
const push = vi.fn()
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ push }) }))

const A = 'queue-a'
const B = 'queue-b'

/** 只记录调用的假设置区域：会被滚动到并短暂加上高亮类。 */
function fakeSection() {
  const classes = new Set<string>()
  const section = {
    scrollIntoView: vi.fn(),
    classList: { add: (c: string) => classes.add(c), remove: (c: string) => classes.delete(c) },
  }
  return { anchor: section as unknown as Element, classes }
}

function setup(sections: Partial<Record<QueueFocus, Element>>) {
  const activeQueueId = ref(A)
  const switchQueue = vi.fn(async (id: string) => {
    activeQueueId.value = id
  })
  const scope = effectScope()
  const focus = scope.run(() =>
    useQueueRouteFocus({
      queueIds: () => [A, B],
      activeQueueId,
      switchQueue,
      findSection: focus => sections[focus] ?? null,
    })
  )!
  return { ...focus, activeQueueId, switchQueue, scope }
}

describe('useQueueRouteFocus', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    route.path = '/queue'
    route.query = {}
    push.mockReset()
  })
  afterEach(() => vi.useRealTimers())

  it('selects the linked queue and scrolls to the cycle settings once', async () => {
    route.query = { queue: B, focus: 'cycle' }
    const trigger = fakeSection()
    const cycle = fakeSection()
    const view = setup({ trigger: trigger.anchor, cycle: cycle.anchor })

    expect(view.preferredQueueId()).toBe(B)
    view.activeQueueId.value = B
    await view.applyFocus()
    expect(cycle.anchor.scrollIntoView).toHaveBeenCalledOnce()
    expect(cycle.classes.has('queue-focus-flash')).toBe(true)
    vi.advanceTimersByTime(2000)
    expect(cycle.classes.size).toBe(0)

    await view.applyFocus()
    expect(cycle.anchor.scrollIntoView).toHaveBeenCalledOnce()
    view.scope.stop()
  })

  it('falls back to the trigger settings when the section is switched off', async () => {
    route.query = { queue: A, focus: 'time' }
    const trigger = fakeSection()
    const view = setup({ trigger: trigger.anchor })
    await view.applyFocus()
    expect(trigger.anchor.scrollIntoView).toHaveBeenCalledOnce()
    view.scope.stop()
  })

  it('ignores unknown queues and follows later links while the page is open', async () => {
    route.query = { queue: 'deleted-queue', focus: 'time' }
    const trigger = fakeSection()
    const time = fakeSection()
    const view = setup({ trigger: trigger.anchor, time: time.anchor })
    expect(view.preferredQueueId()).toBeNull()
    await view.applyFocus()
    expect(time.anchor.scrollIntoView).not.toHaveBeenCalled()

    route.query = { queue: B, focus: 'time' }
    await nextTick()
    await vi.waitFor(() => expect(time.anchor.scrollIntoView).toHaveBeenCalledOnce())
    expect(view.switchQueue).toHaveBeenCalledWith(B)

    view.openTimeline()
    expect(push).toHaveBeenCalledWith({
      path: '/scheduler',
      query: { view: 'timeline', queue: B },
    })
    view.scope.stop()
  })
})
