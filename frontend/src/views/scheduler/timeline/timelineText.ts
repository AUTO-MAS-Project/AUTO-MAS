import {
  hostWall,
  hhmm,
  type HostOffset,
  mmdd,
  splitDuration,
  type MissCause,
  type RunStatus,
  type TimelineBlock,
} from './scheduleTimeline'

type Translate = (key: string, values?: Record<string, unknown>) => string

const K = 'core.scheduler.timeline.'

/** 时间轴各处共用的文案；依赖翻译函数与主机偏移。 */
export function createTimelineText(t: Translate, offset: () => HostOffset) {
  const time = (ms: number) => hhmm(hostWall(ms, offset()))
  const dateTime = (ms: number) => {
    const wall = hostWall(ms, offset())
    return `${mmdd(wall)} ${hhmm(wall)}`
  }
  /** 定时班次的时刻按墙钟标识写（春季跳钟时不存在的 02:30 仍写 02:30），没有时按时刻。 */
  const planned = (ms: number, wall?: string | null) => (wall ? wall.slice(11, 16) : time(ms))
  const plannedDateTime = (ms: number, wall?: string | null) =>
    wall ? `${wall.slice(5, 10)} ${wall.slice(11, 16)}` : dateTime(ms)
  const duration = (ms: number) => {
    const { hours, minutes } = splitDuration(ms)
    return hours ? t(`${K}durationHm`, { hours, minutes }) : t(`${K}durationM`, { minutes })
  }
  const status = (value: RunStatus | null) =>
    value ? t(`${K}status${value[0].toUpperCase()}${value.slice(1)}`) : ''

  const cap = (value: string) => `${value[0].toUpperCase()}${value.slice(1)}`
  const miss = (cause: MissCause) => t(`${K}miss${cap(cause)}`)
  const missTip = (cause: MissCause) => t(`${K}missTip${cap(cause)}`)

  function reason(block: TimelineBlock) {
    switch (block.reason) {
      case 'timed':
        return t(`${K}reasonTimed`)
      case 'cycle':
        return block.estimated ? t(`${K}reasonCycleEstimated`) : t(`${K}reasonCycle`)
      case 'startup':
        return t(`${K}reasonStartup`)
      default:
        return t(`${K}reasonManual`)
    }
  }

  /** 块下方的说明：实际块写起止、结果与晚开始；计划块写时刻与估计耗时。 */
  function caption(block: TimelineBlock) {
    if (block.kind === 'plan') {
      const at = planned(block.startMs, block.plannedWall)
      if (block.miss && block.miss !== 'beforeRecording') {
        return `${at} · ${miss(block.miss)}`
      }
      return block.estimatedSeconds
        ? t(`${K}captionPlanEstimate`, {
            time: at,
            minutes: Math.round(block.estimatedSeconds / 60),
          })
        : at
    }
    const parts = [
      block.status === 'running'
        ? t(`${K}captionRunning`, { start: time(block.startMs) })
        : t(`${K}captionRun`, {
            start: time(block.startMs),
            end: block.endMs ? time(block.endMs) : '?',
          }),
    ]
    if (block.status && !['success', 'running'].includes(block.status)) {
      parts.push(status(block.status))
    }
    if (block.lateMinutes) parts.push(t(`${K}captionLate`, { minutes: block.lateMinutes }))
    return parts.join(' · ')
  }

  return {
    time,
    planned,
    plannedDateTime,
    dateTime,
    duration,
    status,
    miss,
    missTip,
    reason,
    caption,
  }
}

export type TimelineText = ReturnType<typeof createTimelineText>
