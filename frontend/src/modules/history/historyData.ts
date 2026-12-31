import type { HistoryBucket, HistoryDetail } from '@/api'
import type { PullCountStatistics } from '@/modules/history/history'

type StatisticsSource = HistoryBucket | HistoryDetail | null | undefined
type Statistics = NonNullable<StatisticsSource>['data'] | undefined

const valueOf = <T>(data: Statistics, key: string): T | null =>
  (data?.[key]?.value as T | null | undefined) ?? null

/** 只解包服务端已聚合的值，页面不重新聚合或解析日志。 */
export const historyStatistics = (source: StatisticsSource) => ({
  recruit: valueOf<Record<string, number>>(source?.data, 'recruit_statistics'),
  dropSummary: source?.drop_summary ?? [],
  matrix: valueOf<Record<string, string>>(source?.data, 'matrix_statistics'),
  pulls: valueOf<PullCountStatistics>(source?.data, 'pull_count_statistics'),
})
