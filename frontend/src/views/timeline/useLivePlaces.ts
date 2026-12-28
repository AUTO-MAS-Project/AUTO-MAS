import { onScopeDispose, shallowRef, watch, type ComputedRef } from 'vue'
import type { TimelineLiveTask, TimelineWaiting } from '@/api'
import type { TaskRuntimeState } from '@/composables/useTaskRuntimeState'
import { progressOf } from './model/liveTasks'
import { reuse } from './model/reuse'
import { fetchLive } from './timelineApi'

/**
 * 正在跑的各块在哪一行、几点起止。运行树里没有这几样，有任务动一下就另外读一次。
 *
 * 任务一结束后端就不再交回，留着最后读到的：记录写好之前还要靠它画。
 * 在排队的不是任务，状态不会动，由用它的人在该问的时候叫 refresh。
 */
export function useLivePlaces(states: ComputedRef<TaskRuntimeState[]>) {
  const places = shallowRef<ReadonlyMap<string, TimelineLiveTask>>(new Map())
  const waiting = shallowRef<readonly TimelineWaiting[]>([])
  let reading = false
  let stale = false
  let disposed = false
  onScopeDispose(() => (disposed = true))

  async function read() {
    const { tasks, waiting: queued } = await fetchLive()
    const known = new Set([
      ...states.value.map(state => state.taskId),
      ...tasks.map(task => task.taskId),
    ])
    const next = new Map([...places.value].filter(([taskId]) => known.has(taskId)))
    for (const task of tasks) next.set(task.taskId, reuse(task, places.value.get(task.taskId)))
    places.value = next
    waiting.value = reuse(queued, [...waiting.value])
  }

  /** 一次只读一遍；读的途中又变了，读完再读一遍，免得留着旧的。 */
  async function refresh() {
    stale = true
    if (reading) return
    reading = true
    try {
      while (stale && !disposed) {
        stale = false
        await read()
      }
    } catch {
      // 下一次有变化再读；连接断了的话，重连以后状态也会变
    } finally {
      reading = false
    }
  }

  watch(
    () => states.value.map(progressOf).join(';'),
    progress => progress && void refresh(),
    { immediate: true }
  )
  return { places, waiting, refresh }
}
