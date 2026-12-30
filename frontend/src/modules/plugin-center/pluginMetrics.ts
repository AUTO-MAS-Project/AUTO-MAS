export interface StageProgressRange {
  /** 进入该阶段时的起步百分比。 */
  from: number
  /** 该阶段结束前可推进到的百分比上限。 */
  to: number
  /** 无实时字节数据时，按该参考时长线性推进到上限。 */
  expectedMs: number
}

/** 每个真实步骤的进度区间，用于填补阶段之间的真空，避免百分比突然大跳。 */
export function stageProgressRangeOf(
  phase: string | null | undefined,
  message: string | null | undefined
): StageProgressRange | null {
  const text = message ?? ''
  const has = (keyword: string) => text.includes(keyword)
  switch (phase) {
    case 'planning':
      if (has('联合检查插件依赖')) return { from: 6, to: 10, expectedMs: 1800 }
      if (has('核对发行清单') || has('撤包')) return { from: 4, to: 6, expectedMs: 2000 }
      if (has('生成本批插件预览')) return { from: 2, to: 4, expectedMs: 350 }
      return { from: 2, to: 5, expectedMs: 2500 }
    case 'confirm':
      return { from: 10, to: 12, expectedMs: 200 }
    case 'applying':
      if (has('确认现役环境')) return { from: 10, to: 12, expectedMs: 2300 }
      if (has('准备') || has('核验候选') || has('下载') || has('复核'))
        return { from: 12, to: 70, expectedMs: 4500 }
      return { from: 12, to: 25, expectedMs: 3000 }
    case 'handoff':
      if (has('刷盘') || has('备份')) return { from: 72, to: 77, expectedMs: 700 }
      if (has('停止旧后端')) return { from: 78, to: 83, expectedMs: 2600 }
      if (has('关停前')) return { from: 84, to: 89, expectedMs: 1600 }
      if (has('换入')) return { from: 90, to: 94, expectedMs: 950 }
      if (has('验证插件')) return { from: 95, to: 97, expectedMs: 4200 }
      if (has('加载业务配置')) return { from: 98, to: 99, expectedMs: 2500 }
      return { from: 72, to: 80, expectedMs: 3000 }
    case 'repair':
      return { from: 40, to: 60, expectedMs: 5000 }
    default:
      return null
  }
}

/** 没有实时下载数据时，按阶段已消耗时间线性推进到区间上限。 */
export function stageElapsedPercent(range: StageProgressRange, elapsedMs: number): number {
  const ratio = Math.max(0, Math.min(1, elapsedMs / range.expectedMs))
  return range.from + (range.to - range.from) * ratio
}

/** 没有真实字节进度时，按 Runtime 已上报的实际阶段映射到整体进度百分比。 */
export function stageProgressOf(
  phase: string | null | undefined,
  message: string | null | undefined
): number | null {
  return stageProgressRangeOf(phase, message)?.from ?? null
}

/** 插件市场与下载进度共用的字节/下载量展示工具。 */

export interface ByteProgress {
  current: number
  total: number
  percent: number
}

const isFiniteNumber = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value)

/**
 * Runtime 协议中 current/total 以真实字节数上报的下载类阶段。
 * 插件在线安装走独立候选环境准备，下载事件挂在 `candidate.prepare` 上。
 */
const BYTE_PROGRESS_STAGES = new Set([
  'uv.download',
  'python.install',
  'dependencies.sync',
  'candidate.prepare',
])

/** 将 Runtime 下载事件映射为真实字节进度；测速等非字节阶段返回 null。 */
export function byteProgressOf(
  progress: { current?: number; total?: number; item?: string; stage?: string } | null | undefined
): ByteProgress | null {
  if (!progress?.item || !progress.stage || !BYTE_PROGRESS_STAGES.has(progress.stage)) return null
  return byteProgressOfValues(progress.current, progress.total)
}

/** 校验并归一化已下载/总字节，超出或非法值返回 null。 */
export function byteProgressOfValues(
  current: number | null | undefined,
  total: number | null | undefined
): ByteProgress | null {
  if (!isFiniteNumber(current) || !isFiniteNumber(total) || total <= 0) return null
  const loaded = Math.max(0, Math.min(total, current))
  return {
    current: loaded,
    total,
    percent: Math.max(0, Math.min(100, Math.round((loaded / total) * 100))),
  }
}

/** 插件下载中心与插件中心各进度视图共用的百分比口径，保证同一任务到处显示一致。 */
export function installProgressPercent(
  phase: string | null | undefined,
  reportedPercent?: number | null
): number | undefined {
  if (
    phase &&
    (phase === 'queued' ||
      phase === 'running' ||
      phase === 'waiting' ||
      phase === 'restarting' ||
      phase === 'recovering') &&
    typeof reportedPercent === 'number' &&
    Number.isFinite(reportedPercent)
  )
    return Math.max(0, Math.min(100, Math.round(reportedPercent)))
  switch (phase) {
    case 'waiting':
      return 50
    case 'restarting':
    case 'recovering':
      return 67
    case 'succeeded':
    case 'failed':
      return 100
    default:
      return undefined
  }
}

/** 把字节格式化为 0 B / 40.2 KB / 1.23 MB / 1.2 GB 这类紧凑文本。 */
export function formatBytes(bytes: number | null | undefined): string | null {
  if (!isFiniteNumber(bytes) || bytes < 0) return null
  if (bytes < 1024) return `${Math.round(bytes)} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  const digits = value >= 100 ? 0 : value >= 10 ? 1 : 2
  return `${Number(value.toFixed(digits))} ${units[unit]}`
}

/** 仅展示实际已下载的累计字节数，不把包含缓存包的计划总量当作下载总量。 */
export function formatDownloadedBytes(current: number | null | undefined): string | null {
  if (!isFiniteNumber(current) || current < 0) return null
  return formatBytes(current)
}

/** 下载次数按当前语言加千分位，保持卡片里可读的完整数值。 */
export function formatDownloadCount(
  value: number | null | undefined,
  locale?: string
): string | null {
  if (!isFiniteNumber(value) || value < 0) return null
  try {
    return new Intl.NumberFormat(locale || undefined, { maximumFractionDigits: 0 }).format(value)
  } catch {
    return String(Math.round(value))
  }
}
