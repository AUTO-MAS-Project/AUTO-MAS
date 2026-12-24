import { theme } from 'ant-design-vue'
import { computed, type ComputedRef } from 'vue'
import { useTimelineContext, type LaneView } from './context'
import { isDrawn } from './model/runRules'
import type { LaneKind, TimelinePlan, TimelineRun, TimelineScript } from './model/types'

/** 占用什么就是什么颜色；antd 预设色板，深浅色各有一套。 */
const EMULATORS = ['green-7', 'geekblue-6', 'gold-7', 'cyan-7', 'purple-6', 'lime-7'] as const
const SESSIONS = ['magenta-6', 'blue-6', 'purple-7'] as const

/** 同类里排第 nth 个的是什么颜色。 */
function usePalette() {
  const { token } = theme.useToken()
  const preset = (name: string) => (token.value as unknown as Record<string, string>)[name]
  return (kind: LaneKind, nth: number): string => {
    if (kind === 'emulator') return preset(EMULATORS[nth % EMULATORS.length])
    if (kind === 'session') return preset(SESSIONS[nth % SESSIONS.length])
    return kind === 'desktop' ? preset('volcano-7') : token.value.colorTextTertiary
  }
}

/** 一行的颜色；没显示出来的，照加上去以后的给。 */
export function useLaneColor() {
  const ctx = useTimelineContext()
  const colorOf = usePalette()
  return (id: string): string | undefined => {
    const shown = ctx.lanes.value
    const lane = ctx.addableLanes.value.find(entry => entry.id === id)
    return (
      shown.find(entry => entry.id === id)?.color ??
      (lane && colorOf(lane.kind, shown.filter(({ kind }) => kind === lane.kind).length))
    )
  }
}

export function useLaneViews(
  plan: ComputedRef<TimelinePlan>,
  runs: ComputedRef<TimelineRun[]>,
  scripts: ComputedRef<TimelineScript[]>
) {
  const colorOf = usePalette()

  const byLane = computed(() => {
    const groups = new Map<string, TimelineRun[]>()
    for (const run of runs.value) {
      const group = groups.get(run.lane)
      if (group) group.push(run)
      else groups.set(run.lane, [run])
    }
    return groups
  })

  /** 有块排着、有托管选了它的行，去掉了后端也会再补上，不给去 */
  const inUse = computed(
    () =>
      new Set([
        'main',
        ...plan.value.queues.flatMap(queue => queue.items.map(item => item.lane)),
        ...scripts.value.flatMap(script => script.lane ?? []),
      ])
  )

  return computed<LaneView[]>(() => {
    const seen = { desktop: 0, session: 0, emulator: 0, background: 0 }
    return plan.value.lanes.map(lane => {
      const mine = byLane.value.get(lane.id) ?? []
      return {
        ...lane,
        // 颜色按行在同类里的先后给，和名字无关；加一行别的行不变色
        color: colorOf(lane.kind, seen[lane.kind]++),
        runs: mine,
        running: mine.some(run => run.state === 'running'),
        next: mine.find(run => run.state === 'plan')?.start ?? null,
        removable: !inUse.value.has(lane.id) && !mine.some(isDrawn),
      }
    })
  })
}
