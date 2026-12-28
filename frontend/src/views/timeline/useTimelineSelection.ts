import { computed, ref, shallowRef, watch, type ComputedRef, type Ref } from 'vue'
import type { PanelTab, TimelineSelection } from './context'
import { isBusy, isPlanned } from './model/runRules'
import type { Minute, TimelinePlan, TimelineRun } from './model/types'

export interface SelectionOptions {
  plan: ComputedRef<TimelinePlan>
  runs: ComputedRef<TimelineRun[]>
  collapsed: Ref<boolean>
}

const NOTHING: TimelineSelection = {
  source: 'board',
  runKey: null,
  itemId: null,
  scriptId: null,
  file: null,
  powerOf: null,
}

/** 右上看的是哪一块、哪个托管，勾了哪几个账号。 */
export function useTimelineSelection({ plan, runs, collapsed }: SelectionOptions) {
  const chosen = shallowRef<TimelineSelection>(NOTHING)
  const tab = ref<PanelTab>('accounts')
  /** 窄的时候日志也是一页；切过去看一眼，原来那一页还算开着 */
  const side = ref<Exclude<PanelTab, 'log'>>('accounts')
  const picks = shallowRef<string[] | null>(null)
  const logAt = ref<Minute | null>(null)
  /** 点过「设置」以后，再点别的没跑的就停在设置，方便连着改 */
  const settled = ref<PanelTab>('accounts')
  watch(tab, value => {
    if (value === 'log') return
    side.value = value
    if (!current.value || isPlanned(current.value)) settled.value = value
  })

  const byStart = (a: TimelineRun, b: TimelineRun) => (a.start ?? a.due) - (b.start ?? b.due)
  const upcoming = (itemId: string) =>
    runs.value.filter(run => run.itemId === itemId && run.state === 'plan').sort(byStart)[0]

  const items = computed(() => plan.value.queues.flatMap(queue => queue.items))

  /** 选中的那一块移除了、撤销掉了，就换到同一个托管还排着的下一块；一块都没有才是没排。 */
  const selection = computed<TimelineSelection>(() => {
    const { itemId, scriptId, file } = chosen.value
    if (itemId === null || items.value.some(({ id }) => id === itemId)) return chosen.value
    const mine = items.value.filter(item => item.scriptId === scriptId && item.file === file)
    const next = runs.value
      .filter(run => run.state === 'plan' && mine.some(({ id }) => id === run.itemId))
      .sort(byStart)[0]
    return { ...chosen.value, itemId: next?.itemId ?? mine[0]?.id ?? null }
  })

  /** 看着排队的那一次，开跑以后换成了哪个 key；记着它，跑完才还认得 */
  let begun: { from: string; to: string } | null = null

  const current = computed<TimelineRun | null>(old => {
    const { runKey, itemId, scriptId, powerOf } = selection.value
    const key = begun?.from === runKey ? begun?.to : runKey
    const exact = runs.value.find(run => run.key === key)
    if (exact) return exact
    // 直接开始的和没排过的都没有 itemId，还要认托管，不然点别的托管会停在正在跑的上
    const mine = (run: TimelineRun) => run.itemId === itemId && run.scriptId === scriptId
    // 看着它排队的，开跑以后受理时刻变了，接着看它
    if (old && mine(old) && isBusy(old)) {
      const same = runs.value.find(run => run.key === old.key)
      if (same) return same
      const started = old.taskId === null && runs.value.find(run => mine(run) && isBusy(run))
      if (started) {
        if (runKey) begun = { from: runKey, to: started.key }
        return started
      }
    }
    // 时刻改了就是新的一次，跟到这一块最近的那次上
    if (itemId !== null) return upcoming(itemId) ?? null
    if (powerOf === null) return null
    const next = (run: TimelineRun) =>
      run.power !== null && run.queueId === powerOf && isPlanned(run)
    return runs.value.find(next) ?? null
  })

  const picking = computed(
    () =>
      selection.value.source === 'bin' &&
      (tab.value === 'log' ? side.value : tab.value) === 'accounts' &&
      (!current.value || isPlanned(current.value))
  )

  function show(run: TimelineRun, source: TimelineSelection['source'], at: Minute | null = null) {
    logAt.value = at
    chosen.value = {
      source,
      runKey: run.key,
      itemId: run.itemId,
      scriptId: run.scriptId,
      file: run.file,
      powerOf: run.power === null ? null : run.queueId,
    }
    picks.value = null
    tab.value = isPlanned(run) ? settled.value : 'accounts'
  }

  function selectRun(run: TimelineRun, at?: Minute) {
    show(run, 'board', at)
  }

  /**
   * 点左上的托管：在跑的先看它在跑的那一次，没在跑就挑账号；
   * 再点一下换到它排着的下一块，转一圈回来。
   */
  function selectScript(scriptId: string, userId?: string) {
    const again = selection.value.scriptId === scriptId
    const kept = again && selection.value.source === 'bin' ? picks.value : null
    const wasOnSettings = tab.value === 'settings'
    if (!(again && userId && picking.value)) step(scriptId, again)
    if (current.value && !isPlanned(current.value)) return
    chosen.value = { ...selection.value, source: 'bin' }
    picks.value = userId ? [userId] : kept
    if (!collapsed.value && !(again && wasOnSettings)) tab.value = 'accounts'
  }

  function step(scriptId: string, again: boolean) {
    const mine = runs.value.filter(run => run.scriptId === scriptId)
    const live = mine.filter(isBusy).sort(byStart)[0]
    const planned = mine.filter(run => run.state === 'plan').sort(byStart)
    const ids = [
      ...new Set([
        ...planned.map(run => run.itemId),
        ...items.value.filter(item => item.scriptId === scriptId).map(item => item.id),
      ]),
    ].filter(id => id !== null)
    const ring = [...(live ? [live.key] : []), ...(ids.length ? ids : [''])]
    const at = !again
      ? -1
      : current.value && isBusy(current.value)
        ? 0
        : ring.indexOf(selection.value.itemId ?? '')
    const next = ring[(at + 1) % ring.length]
    if (live && next === live.key) return show(live, 'bin')
    const run = next ? upcoming(next) : undefined
    if (run) return show(run, 'bin')
    chosen.value = { ...NOTHING, source: 'bin', itemId: next || null, scriptId }
    picks.value = null
    tab.value = collapsed.value ? settled.value : 'accounts'
  }

  /** 点左上的脚本文件：在跑的，没有就看下一次；都没有的看它自己那一条。 */
  function selectFile(path: string) {
    const mine = runs.value.filter(run => run.file === path)
    const run = mine.find(isBusy) ?? mine.find(isPlanned)
    if (run) return show(run, 'board')
    const item = items.value.find(({ file }) => file === path)
    if (!item) return
    chosen.value = { ...NOTHING, source: 'bin', itemId: item.id, file: path }
    picks.value = null
    tab.value = 'accounts'
  }

  /** 新建的块存好以后换了 id。 */
  function renamed(ids: ReadonlyMap<string, string>) {
    const { itemId, powerOf } = chosen.value
    const [item, queue] = [itemId && ids.get(itemId), powerOf && ids.get(powerOf)]
    if (!item && !queue) return
    chosen.value = {
      ...chosen.value,
      itemId: item || itemId,
      powerOf: queue || powerOf,
      runKey: null,
    }
  }

  return {
    /** 点的是哪个，安排变了也不变 */
    chosen,
    selection,
    current,
    tab,
    picks,
    picking,
    logAt,
    selectRun,
    selectScript,
    selectFile,
    renamed,
  }
}
