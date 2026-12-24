/** 一步改动：改前、改后各一份。撤销只看这两份的差别。 */
export interface Step<T> {
  before: T
  after: T
}

export interface HistoryOptions<T> {
  limit?: number
  mergeMs?: number
  clock?: () => number
  /** 并进上一步时，这一步的改动接到上一步的改后那份上 */
  join?: (last: T, step: Step<T>) => T
}

/** 撤销、重做。存的是整份状态的引用，状态本身不能原地改。 */
export function createHistory<T>({
  limit = 80,
  mergeMs = 800,
  clock = () => performance.now(),
  join = (_, step) => step.after,
}: HistoryOptions<T> = {}) {
  let past: Step<T>[] = []
  let future: Step<T>[] = []
  let last = { key: '', time: 0 }

  return {
    /** 记一步，交回记下的那一步。同一个 key 连着改（按住方向键）并成一步 */
    push(step: Step<T>, key = ''): Step<T> {
      const time = clock()
      const merge = key !== '' && key === last.key && time - last.time < mergeMs
      last = { key, time }
      const old = past.at(-1)
      const next = merge && old ? { before: old.before, after: join(old.after, step) } : step
      past = [...(merge ? past.slice(0, -1) : past), next].slice(-limit)
      future = []
      return next
    },
    /** 交回要退掉的那一步，没得撤是 null */
    undo(): Step<T> | null {
      const step = past.at(-1)
      if (!step) return null
      // 撤过一次再改就是新的一步，不和撤之前的合并
      last = { key: '', time: 0 }
      past = past.slice(0, -1)
      future = [...future, step]
      return step
    },
    redo(): Step<T> | null {
      const step = future.at(-1)
      if (!step) return null
      last = { key: '', time: 0 }
      future = future.slice(0, -1)
      past = [...past, step]
      return step
    },
    get canUndo() {
      return past.length > 0
    },
    get canRedo() {
      return future.length > 0
    },
    /** 把记着的每一份都改一遍：存好以后换了 id、过了零点换了基准日 */
    rewrite(change: (state: T) => T): void {
      const both = ({ before, after }: Step<T>) => ({
        before: change(before),
        after: change(after),
      })
      past = past.map(both)
      future = future.map(both)
    },
    /** 记下现在的样子，交回一个退回来的函数；没存进去的那几步不留在栈里 */
    mark(): () => void {
      const [was, next] = [past, future]
      return () => ([past, future] = [was, next])
    },
  }
}
