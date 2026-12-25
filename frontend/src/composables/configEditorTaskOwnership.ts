import { customRef, shallowReactive } from 'vue'

const owned = shallowReactive(new Set<string>())
export const configEditorTaskIds: ReadonlySet<string> = owned

/** 与配置页持有的任务 UUID 同生共灭；刷新不会恢复本页已经失去的会话归属。 */
export function configEditorTaskRef() {
  let taskId: string | null = null
  return customRef<string | null>((track, trigger) => ({
    get() {
      track()
      return taskId
    },
    set(value) {
      if (value === taskId) return
      const previous = taskId
      taskId = value
      if (previous) owned.delete(previous)
      if (value) owned.add(value)
      trigger()
    },
  }))
}
