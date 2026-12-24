import { computed, ref, shallowRef, watch, type ComputedRef } from 'vue'
import { dayOf, type Clock } from './model/clock'
import { hostWall, minuteFromIso } from './model/configTime'
import { isFile } from './model/fileQueue'
import { createHistory } from './model/history'
import { applyDiff } from './model/planDiff'
import { planChanges } from './model/queueChanges'
import type { QueueSource, QueueWrite } from './model/queueFields'
import { matchIds, renameIds } from './model/queueIds'
import { shiftDays } from './model/shiftDays'
import type { TimelinePlan, TimelineQueue } from './model/types'

export interface PlanEditingOptions {
  /** 后端现在的安排；source 换了就是重新读到了 */
  saved: ComputedRef<{ plan: TimelinePlan; source: QueueSource }>
  clock: ComputedRef<Clock>
  /** 写回，交回新建的队列：临时 id → 真的 id */
  apply(writes: QueueWrite[]): Promise<Record<string, string>>
  /** 重新读一遍后端，读完 saved 就是新的 */
  reload(): Promise<void>
  /** 没存进去，已经退回 */
  onError(error: unknown): void
  /** 存进去了，没读回来 */
  onUnread(error: unknown): void
  /** 新建的块存好以后换了 id，脚本文件挪了位置也换，选中的跟着换 */
  onRenamed(ids: ReadonlyMap<string, string>): void
}

/** 要写回的样子；entry 是撤销栈里对应的那一份。 */
interface Goal {
  plan: TimelinePlan
  entry: TimelinePlan
}

/** 脚本文件的 id 跟着它所在的队列走，挪了位置就变了；看着它的要跟过去。 */
function movedFiles(before: TimelinePlan, after: TimelinePlan): Map<string, string> {
  const filesOf = (plan: TimelinePlan) =>
    plan.queues.flatMap(({ items }) => items.filter(isFile)).map(({ id, file }) => ({ id, file }))
  const [old, now] = [filesOf(before), filesOf(after)]
  const gone = old.filter(({ id }) => !now.some(other => other.id === id))
  const fresh = now.filter(({ id }) => !old.some(other => other.id === id))
  return new Map(
    gone.flatMap(({ id, file }): [string, string][] => {
      const same = fresh.filter(other => other.file === file)
      return same.length === 1 ? [[id, same[0].id]] : []
    })
  )
}

const isLooping = (queue: TimelineQueue | undefined) => !!queue?.loop && !queue.paused

/**
 * 先在本地改、画面马上变，再排队写回。
 *
 * 一次只写一批：写的途中又改了，等这批写完、读回来，把后改的那几步接到读回来的安排上再写，
 * 所以中间几步合成一步写，旧页面同时改的也不会被盖掉。
 */
export function usePlanEditing(options: PlanEditingOptions) {
  const history = createHistory<TimelinePlan>({
    join: (last, { before, after }) => applyDiff(last, before, after),
  })
  const steps = ref(0) // 撤销记录不是响应式的，变了就加一
  const local = shallowRef<TimelinePlan | null>(null)
  const preview = shallowRef<TimelinePlan | null>(null)
  const saving = ref(false)
  let goal: Goal | null = null
  /** 写进去了、还没读回来的那一批。读回来以前没有新的底稿，不能接着写，会把新建的再建一遍 */
  let unread: (Goal & { created: Record<string, string> }) | null = null
  let rollback: (() => void) | null = null
  const renamed = new Map<string, string>()

  const settled = computed(() => local.value ?? options.saved.value.plan)
  const plan = computed(() => preview.value ?? settled.value)

  /** 栈里、没写完的都改一遍；同一份改完还得是同一份，写完要靠它认。 */
  function rewrite(change: (plan: TimelinePlan) => TimelinePlan) {
    const done = new Map<TimelinePlan, TimelinePlan>()
    const once = (entry: TimelinePlan) => {
      const next = done.get(entry) ?? change(entry)
      done.set(entry, next)
      return next
    }
    history.rewrite(once)
    if (goal) goal = { plan: once(goal.plan), entry: once(goal.entry) }
    if (unread) unread = { ...unread, plan: once(unread.plan), entry: once(unread.entry) }
    if (local.value) local.value = once(local.value)
  }

  /** 写完读回来了：换上后端的 id，栈里的那一份也换成存下来的样子。 */
  function land() {
    if (!unread) return
    const { plan: target, entry, created } = unread
    unread = null
    rollback = null // 栈里要换 id，之前记下的不能再拿来退
    const fresh = options.saved.value.plan
    const ids = matchIds(target, fresh, created)
    const rename = (old: TimelinePlan) => (ids.size ? renameIds(old, ids) : old)
    const written = rename(target)
    const own = new Set(written.queues.map(queue => queue.id))
    // 存一遍会取整、补默认值，下次撤销拿没存过的比，会当成别处改过
    const stored = { ...fresh, queues: fresh.queues.filter(queue => own.has(queue.id)) }
    const landed = applyDiff(rename(entry), written, stored)
    rewrite(old => (old === entry ? landed : rename(old)))
    if (goal) {
      goal = { ...goal, plan: applyDiff(fresh, written, goal.plan) }
      local.value = goal.plan
    }
    if (!ids.size) return
    for (const [from, to] of ids) renamed.set(from, to)
    options.onRenamed(ids)
  }

  // 计划里的时刻从基准日算起，过了零点基准日变了，没写回的和栈里的跟着平移
  watch(options.clock, (next, previous) => {
    const days = dayOf(previous.toMinute(next.base))
    if (days) rewrite(entry => shiftDays(entry, -days))
  })

  // 没读回来的，别处又读到了就接上
  watch(
    () => options.saved.value.source,
    () => {
      if (!unread || saving.value) return
      land()
      local.value = null
    }
  )

  async function readBack() {
    await options.reload()
    land()
  }

  async function flush() {
    if (saving.value) return
    saving.value = true
    try {
      if (unread) await readBack()
      while (goal) {
        const target: Goal = goal
        const undo = rollback
        goal = rollback = null
        const { plan: base, source } = options.saved.value
        const writes = planChanges(base, target.plan, source, options.clock.value)
        if (writes.length) {
          const created = await options.apply(writes).catch((error: unknown) => {
            rollback = undo // 写的途中又改的那几步接在它后面，一起退
            throw error
          })
          unread = { ...target, created }
          await readBack()
        }
      }
      local.value = null
    } catch (error) {
      if (unread && !goal) return options.onUnread(error)
      // 存不进去就退回后端的样子，那几步也不留在撤销里；不然下一次改、下一次撤销都会带上它
      goal = null
      local.value = unread?.plan ?? null
      rollback?.()
      rollback = null
      steps.value++
      options.onError(error)
      if (!unread) await options.reload().catch(() => undefined)
    } finally {
      saving.value = false
    }
  }

  function set(next: Goal, undo: () => void) {
    const files = movedFiles(settled.value, next.plan)
    preview.value = null
    goal = next
    local.value = next.plan
    rollback ??= undo
    steps.value++
    if (files.size) options.onRenamed(files)
    void flush()
  }

  /**
   * 停用、删掉以后又回来的，和从别的队列接过来的循环，后端会从现在重新数；
   * 原来的下次还没过就接着用它。
   */
  function keepNext(
    next: TimelinePlan,
    before: TimelinePlan,
    wasThere: (old: TimelineQueue | undefined) => boolean
  ): TimelinePlan {
    const clock = options.clock.value
    const now = clock.toMinute(hostWall(new Date()))
    const queues = next.queues.map(queue => {
      const { loop } = queue
      const old = before.queues.find(({ id }) => id === queue.id)
      if (!loop || loop.next !== null || !isLooping(queue) || isLooping(old)) return queue
      // 接过来的循环还是原来那个对象
      const giver = before.queues.find(other => other.loop === loop && isLooping(other))
      if (!giver && !wasThere(old)) return queue
      const due = minuteFromIso((giver ?? queue).saved?.Cycle.NextRunAt, clock)
      return due !== null && due > now ? { ...queue, loop: { ...loop, next: due } } : queue
    })
    return { ...next, queues }
  }

  /** 只退（或重做）自己那一步动过的，现在的安排以读回来的为准。 */
  function step(direction: 'undo' | 'redo') {
    const undo = history.mark()
    const move = history[direction]()
    if (!move) return
    const [from, to] = direction === 'undo' ? [move.after, move.before] : [move.before, move.after]
    const now = settled.value
    const next = applyDiff(now, from, to)
    if (next !== now) return set({ plan: keepNext(next, now, () => true), entry: to }, undo)
    preview.value = null
    steps.value++
  }

  return {
    plan,
    /** 不带拖动预览的 */
    settled,
    preview,
    saving: computed(() => saving.value),
    edit(change: (plan: TimelinePlan) => TimelinePlan, key?: string) {
      const before = settled.value
      const after = change(before)
      if (after === before) {
        preview.value = null
        return
      }
      const undo = history.mark()
      const { after: entry } = history.push({ before, after }, key)
      // 关着的循环重新打开，本来就从现在数起；只有停用的才接着原来的
      set({ plan: keepNext(after, before, old => !!old?.paused), entry }, undo)
    },
    undo: () => step('undo'),
    redo: () => step('redo'),
    editStep: computed(() => steps.value),
    realId: (id: string) => renamed.get(id) ?? id,
    canUndo: computed(() => (steps.value, history.canUndo)),
    canRedo: computed(() => (steps.value, history.canRedo)),
  }
}
