import type { HistoryDropSummary } from '@/api'

export interface DropSummaryEntry {
  item: string
  count: number
  byStage: Record<string, number>
  byScript: Record<string, number>
}

/** 按数量降序、物品名升序排序；同后端汇总顺序，托管筛选后重新排序。 */
const orderEntries = (entries: DropSummaryEntry[]): DropSummaryEntry[] =>
  entries.sort((a, b) => b.count - a.count || a.item.localeCompare(b.item))

/** 托管筛选：选中托管时只保留该托管发生的物品。 */
export const dropSummaryEntries = (
  summary: readonly HistoryDropSummary[],
  script?: string
): DropSummaryEntry[] => {
  if (!script) {
    return orderEntries(
      summary.map(entry => ({
        item: entry.item,
        count: entry.count,
        byStage: entry.by_stage ?? {},
        byScript: entry.by_script ?? {},
      }))
    )
  }
  return orderEntries(
    summary
      .map(entry => ({
        item: entry.item,
        count: entry.by_script?.[script] ?? 0,
        byStage: {},
        byScript: { [script]: entry.by_script?.[script] ?? 0 },
      }))
      .filter(entry => entry.count > 0)
  )
}

/** 汇总里出现过的托管名称，用于按托管分层筛选。 */
export const dropSummaryScripts = (summary: readonly HistoryDropSummary[]): string[] => {
  const scripts = new Set<string>()
  for (const entry of summary) {
    for (const script of Object.keys(entry.by_script ?? {})) {
      if (script) scripts.add(script)
    }
  }
  return [...scripts].sort((a, b) => a.localeCompare(b))
}
