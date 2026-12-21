import { describe, expect, it } from 'vite-plus/test'
import type { QueueTimelineOut } from '@/api'
import {
  axisTicks,
  buildTimeline,
  clampWindow,
  FULL_DAY,
  hostWall,
  isFullDay,
  offsetLabel,
  queryRange,
  resetLeft,
  splitDuration,
  windowAround,
  zoomLeft,
  zoomWidth,
} from './scheduleTimeline'

const UTC8 = 480
// 2026-12-07 10:00 (UTC+8)，周一
const NOW = Date.parse('2026-12-07T10:00:00+08:00')

const queue = (queueId: string, name: string, extra: Record<string, unknown> = {}) => ({
  queueId,
  name,
  timeEnabled: true,
  cycleEnabled: false,
  cycleIntervalMinutes: 0,
  startupMode: 'Never',
  startupWillRun: false,
  timeSetCount: 2,
  items: [],
  ...extra,
})

const plan = (queueId: string, at: string, skipped: string[] = []) => ({
  queueId,
  reason: 'timed',
  plannedAt: at,
  timeSetId: 't',
  estimated: false,
  skippedQueueItemIds: skipped,
})

function sample(): QueueTimelineOut {
  return {
    code: 200,
    status: 'success',
    message: '',
    now: '2026-12-07T10:00:00+08:00',
    hostUtcOffsetMinutes: UTC8,
    automationPaused: false,
    truncated: false,
    queues: [
      queue('q1', '日常', {
        estimatedSeconds: 90 * 60,
        estimateSamples: 3,
        items: [
          { queueItemId: 'i1', scriptId: 's1', name: 'MAA', days: ['Monday'] },
          { queueItemId: 'i2', scriptId: 's2', name: 'ZZZ', days: [] },
        ],
      }),
      queue('q2', '终末地', { estimatedSeconds: 30 * 60, estimateSamples: 1 }),
      queue('q3', '崩铁', { timeEnabled: false, timeSetCount: 2 }),
      queue('q4', '启动', { timeEnabled: false, timeSetCount: 0, startupWillRun: true }),
    ],
    occurrences: [
      plan('q1', '2026-12-07T08:00:00+08:00'),
      plan('q2', '2026-12-07T09:00:00+08:00'),
      plan('q1', '2026-12-07T20:00:00+08:00', ['i1']),
      plan('q2', '2026-12-07T21:00:00+08:00'),
    ],
    runs: [
      {
        taskId: 'r1',
        queueId: 'q1',
        trigger: 'timed',
        plannedAt: '2026-12-07T08:00:00+08:00',
        startedAt: '2026-12-07T08:06:00+08:00',
        endedAt: '2026-12-07T09:30:00+08:00',
        status: 'failed',
        scripts: [{ spanId: 's', name: 'MAA', startedAt: '', status: 'failed', users: [] }],
      },
      {
        taskId: 'r2',
        queueId: 'q2',
        trigger: 'timed',
        plannedAt: '2026-12-07T09:00:00+08:00',
        startedAt: '2026-12-07T09:30:10+08:00',
        endedAt: null,
        status: 'running',
        scripts: [],
      },
    ],
  } as unknown as QueueTimelineOut
}

const label = (weekday: string) => weekday.slice(0, 3)

describe('scheduleTimeline', () => {
  it('reads host wall clock independent of the browser zone', () => {
    const wall = hostWall(NOW, UTC8)
    expect([wall.year, wall.month, wall.day, wall.hour, wall.minute]).toEqual([2026, 12, 7, 10, 0])
    expect(wall.weekday).toBe('Monday')
    expect(hostWall(NOW, -300).day).toBe(6)
    expect(offsetLabel(UTC8)).toBe('UTC+8')
    expect(offsetLabel(-270)).toBe('UTC-4:30')
    expect(resetLeft('06:00')).toBe(25)
  })

  it('builds today, next and past ranges in host time', () => {
    // 两端各多查 3 小时：区间跨夏令时切换时那天的偏移和现在不同，多出的部分按主机日期筛掉
    expect(queryRange('today', 0, NOW, UTC8)).toMatchObject({
      start: '2026-12-06T21:00:00+08:00',
      end: '2026-12-08T02:59:59+08:00',
      days: 1,
    })
    const next = queryRange('next7', 7, NOW, UTC8)
    expect([next.start, next.end]).toEqual([
      '2026-12-13T21:00:00+08:00',
      '2026-12-21T02:59:59+08:00',
    ])
    const past = queryRange('past7', 0, NOW, UTC8)
    expect([past.start, past.end]).toEqual([
      '2026-11-30T21:00:00+08:00',
      '2026-12-08T02:59:59+08:00',
    ])
  })

  it('replaces matched plans with actual runs and flags late starts', () => {
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(sample(), 'today', range.firstDayIndex, 1, label)

    expect(view.rows.map(row => row.key)).toEqual(['q1', 'q2'])
    expect(view.hiddenQueues).toBe(2)
    expect(view.startupQueues.map(q => q.queueId)).toEqual(['q4'])
    expect(view.timedOff.map(q => q.queueId)).toEqual(['q3'])

    const [run, future] = view.rows[0].blocks
    expect(run).toMatchObject({ kind: 'run', status: 'failed', lateMinutes: 6 })
    expect(run.width).toBeCloseTo((84 / 1440) * 100)
    // 08:00 计划、08:06 开始：等待段从 08:00 画到 08:06
    expect(run.planCount).toBe(1)
    expect(run.wait!.left).toBeCloseTo((480 / 1440) * 100)
    expect(run.wait!.width).toBeCloseTo((6 / 1440) * 100)
    expect(future).toMatchObject({ kind: 'plan', past: false, skippedNames: ['MAA'] })
    expect(future.width).toBeCloseTo((90 / 1440) * 100)

    const running = view.rows[1].blocks[0]
    expect(running).toMatchObject({ kind: 'run', status: 'running', lateMinutes: 30 })
    expect(running.endMs).toBe(NOW)

    expect(view.done).toEqual({ success: 0, failed: 1, running: 1 })
    expect(view.plannedCount).toBe(4)
    expect(view.failedRuns.map(b => b.key)).toEqual(['run-r1'])
    expect(view.lateRuns.map(b => b.key)).toEqual(['run-r1', 'run-r2'])
    expect(view.upcoming?.queueId).toBe('q1')
    expect(view.upcomingMs).toBe(10 * 3_600_000)
  })

  it('reports overlaps from estimated durations', () => {
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(sample(), 'today', range.firstDayIndex, 1, label)
    expect(view.conflicts).toHaveLength(1)
    expect(view.conflicts[0]).toMatchObject({ overlapMinutes: 30 })
    expect(view.conflicts[0].first.queueId).toBe('q1')
    expect(view.conflicts[0].second.queueId).toBe('q2')
  })

  it('lays out days as rows in seven-day views', () => {
    const range = queryRange('next7', 0, NOW, UTC8)
    const week = buildTimeline(sample(), 'next7', range.firstDayIndex, 7, label)
    expect(week.rows).toHaveLength(7)
    expect(week.rows[0]).toMatchObject({ title: '12-07 Mon', isToday: true })
    expect(week.rows[0].blocks).toHaveLength(4)
    expect(week.nowRowKey).toBe(week.rows[0].key)
  })

  it('fills the two-hour cell for plans without an estimate', () => {
    const data = sample()
    data.queues[1].estimatedSeconds = null
    data.occurrences.push(plan('q2', '2026-12-07T21:30:00+08:00') as never)
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    const cells = view.rows[1].blocks.filter(b => b.cell)
    // 21:00 与 21:30 同在 20:00–22:00 一格，平分该格
    expect(cells).toHaveLength(2)
    const cell = (2 / 24) * 100
    expect(cells[0].left).toBeCloseTo(10 * cell)
    expect(cells[0].width).toBeCloseTo(cell / 2)
    expect(cells[1].left).toBeCloseTo(10.5 * cell)
    expect(cells[0].tickLeft).toBeCloseTo(96)
    expect(cells[1].tickLeft).toBeCloseTo(50)
    // 无估计的格块只作为被撞的一方，不会自己报冲突
    expect(view.conflicts.every(c => c.first.queueId === 'q1')).toBe(true)
  })

  it('counts only runs that stand in for a plan as planned', () => {
    const data = sample()
    data.runs!.push({
      taskId: 'r3',
      queueId: 'q2',
      trigger: 'timed',
      plannedAt: '2026-12-07T03:00:00+08:00',
      startedAt: '2026-12-07T03:00:05+08:00',
      endedAt: '2026-12-07T03:20:00+08:00',
      status: 'success',
      scripts: [],
    } as never)
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    expect(view.plannedCount).toBe(4)
    expect(view.done.success).toBe(1)
  })

  it('explains why a past plan did not run', () => {
    const data = sample()
    data.recordingSince = '2026-12-07T02:00:00+08:00'
    data.uptime = [
      { start: '2026-12-07T02:00:00+08:00', end: '2026-12-07T05:00:00+08:00' },
      { start: '2026-12-07T06:30:00+08:00', end: '2026-12-07T10:00:00+08:00' },
    ]
    data.missed = [
      { queueId: 'q2', reason: 'timed', plannedAt: '2026-12-07T03:00:00+08:00', cause: 'blocked' },
    ]
    data.occurrences.push(
      plan('q2', '2026-12-07T01:00:00+08:00') as never, // 开始记录前
      plan('q2', '2026-12-07T03:00:00+08:00') as never, // 定时器记了「未连接」
      plan('q2', '2026-12-07T06:00:00+08:00') as never, // 后端不在线
      plan('q2', '2026-12-07T07:00:00+08:00') as never, // 在线却没有记录
      plan('q2', '2026-12-07T09:50:00+08:00') as never // 刚过 10 分钟，还不判定
    )
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    const misses = view.rows[1].blocks
      .filter(b => b.kind === 'plan')
      .map(b => [(new Date(b.startMs).getUTCHours() + 8) % 24, b.miss])
    expect(misses).toEqual([
      [1, 'beforeRecording'],
      [3, 'blocked'],
      [6, 'offline'],
      [7, 'unknown'],
      [9, null],
      [21, null],
    ])
    // 在线却没有记录的只标出、不计数：计划按现在的配置展开，当时可能还没有这条定时
    expect(view.missedPlans.map(b => b.miss)).toEqual(['blocked', 'offline'])
    expect(view.stats.find(stat => stat.queueId === 'q2')?.missed).toBe(2)
    expect(view.recordingSince).toBe(Date.parse('2026-12-07T02:00:00+08:00'))
  })

  it('marks runs and estimated plans that cross the daily reset', () => {
    const data = sample()
    data.occurrences.push(plan('q1', '2026-12-07T03:30:00+08:00') as never)
    const range = queryRange('next7', 0, NOW, UTC8)
    const view = buildTimeline(data, 'next7', range.firstDayIndex, 7, label, 4 * 60)
    const crossing = view.crossReset.map(b => b.key)
    // 03:30 起 90 分钟的估计跨过 04:00，但已过去的计划不提醒；09:00 起跑的运行不跨
    expect(crossing).toEqual([])
    const block = view.rows[0].blocks.find(
      b => b.plannedMs === Date.parse('2026-12-07T03:30:00+08:00')
    )
    expect(block?.resetTickLeft).toBeCloseTo((30 / 90) * 100)

    const later = sample()
    later.occurrences.push(plan('q1', '2026-12-08T03:30:00+08:00') as never)
    const next = buildTimeline(later, 'next7', range.firstDayIndex, 7, label, 4 * 60)
    expect(next.crossReset.map(b => b.plannedMs)).toEqual([Date.parse('2026-12-08T03:30:00+08:00')])
  })

  it('draws overlap bands and sums plans and runs per queue', () => {
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(sample(), 'today', range.firstDayIndex, 1, label)
    // 20:00 起 90 分钟与 21:00 重叠：两行都画 21:00–21:30 的带
    for (const row of view.rows) {
      expect(row.bands).toHaveLength(1)
      expect(row.bands[0].left).toBeCloseTo((21 / 24) * 100)
      expect(row.bands[0].width).toBeCloseTo((30 / 1440) * 100)
    }
    const [daily, endfield] = view.stats
    expect(daily).toMatchObject({ queueId: 'q1', planned: 2, runs: 1, failed: 1, missed: 0 })
    expect(daily.medianMs).toBe(84 * 60_000)
    expect(daily.avgLateMinutes).toBe(6)
    // 运行中的不算耗时
    expect(endfield).toMatchObject({ queueId: 'q2', planned: 2, runs: 1, medianMs: null })
  })

  it('splits countdowns into whole hours and minutes', () => {
    expect(splitDuration(90 * 60_000 + 1)).toEqual({ hours: 1, minutes: 31 })
    expect(splitDuration(-5)).toEqual({ hours: 0, minutes: 0 })
  })

  it('draws a run that crosses midnight on each day and counts it once', () => {
    const data = sample()
    data.occurrences = []
    data.runs = [
      {
        taskId: 'night',
        queueId: 'q1',
        trigger: 'manual',
        plannedAt: null,
        startedAt: '2026-12-06T23:30:00+08:00',
        endedAt: null,
        status: 'running',
        scripts: [],
      },
    ] as never
    const range = queryRange('today', 0, NOW, UTC8)
    const today = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    const [segment] = today.rows[0].blocks
    expect(segment.continued).toBe(true)
    expect(segment.left).toBe(0)
    expect(segment.width).toBeCloseTo((10 / 24) * 100) // 00:00 画到现在 10:00
    expect(today.done.running).toBe(1)

    const week = queryRange('past7', 0, NOW, UTC8)
    const past = buildTimeline(data, 'past7', week.firstDayIndex, 7, label)
    const drawn = past.rows.flatMap(row => row.blocks.map(b => [row.key, b.continued]))
    expect(drawn).toEqual([
      [String(week.firstDayIndex + 5), false],
      [String(week.firstDayIndex + 6), true],
    ])
    expect(past.done.running).toBe(1)
  })

  it('places blocks with the offset in force at that moment around a DST switch', () => {
    // 多伦多：11-01 06:00Z 起从 UTC-4 换成 UTC-5，现在是 11-03 12:00（UTC-5）
    const data = sample()
    data.now = '2026-11-03T12:00:00-05:00'
    data.hostUtcOffsetMinutes = -300
    data.hostOffsets = [
      { since: '2026-10-27T00:00:00Z', minutes: -240 },
      { since: '2026-11-01T06:00:00Z', minutes: -300 },
    ]
    data.runs = []
    data.occurrences = [
      plan('q1', '2026-10-30T08:00:00-04:00'),
      plan('q1', '2026-11-02T08:00:00-05:00'),
    ] as never
    const range = queryRange('past7', 0, Date.parse(data.now), -300)
    const view = buildTimeline(data, 'past7', range.firstDayIndex, 7, label)
    const blocks = view.rows.flatMap(row => row.blocks)
    // 两天都画在 08:00，而不是按现在的偏移把夏令时那天画到 07:00
    expect(blocks.map(b => Math.round((b.left / 100) * 1440))).toEqual([480, 480])
  })

  it('keeps a skipped spring-forward slot apart from the real slot after it', () => {
    // 纽约：03-14 07:00Z 起从 UTC-5 换成 UTC-4，02:00–03:00 不存在。02:30 那班在跳钟时补跑，
    // 位置排在 03:00；它和真实的 03:30 是两班，运行只顶替 02:30。
    const data = sample()
    data.now = '2027-03-14T03:10:00-04:00'
    data.hostUtcOffsetMinutes = -240
    data.hostOffsets = [
      { since: '2027-03-13T00:00:00Z', minutes: -300 },
      { since: '2027-03-14T07:00:00Z', minutes: -240 },
    ]
    data.occurrences = [
      { ...plan('q1', '2027-03-14T03:00:00-04:00'), plannedWall: '2027-03-14T02:30:00' },
      { ...plan('q1', '2027-03-14T03:30:00-04:00'), plannedWall: '2027-03-14T03:30:00' },
    ] as never
    data.runs = [
      {
        taskId: 'gap',
        queueId: 'q1',
        trigger: 'timed',
        plannedAt: '2027-03-14T03:00:00-04:00',
        plannedWall: '2027-03-14T02:30:00',
        startedAt: '2027-03-14T03:00:30-04:00',
        endedAt: '2027-03-14T03:05:00-04:00',
        status: 'success',
        scripts: [],
      },
    ] as never
    const range = queryRange('today', 0, Date.parse(data.now), -240)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    const blocks = view.rows.flatMap(row => row.blocks)

    const run = blocks.find(b => b.kind === 'run')!
    expect([run.plannedWall, run.planCount, run.lateMinutes]).toEqual([
      '2027-03-14T02:30:00',
      1,
      null,
    ])
    const plans = blocks.filter(b => b.kind === 'plan')
    expect(plans.map(b => [b.plannedWall, b.past])).toEqual([['2027-03-14T03:30:00', false]])
    expect(view.plannedCount).toBe(2)
  })

  it('lets a later slot stand in for merged slots that land on the same moment', () => {
    // 02:15 和 02:30 都在跳钟区间里，换算后同为 03:00；定时器把两班并成一次派发
    const data = sample()
    data.now = '2027-03-14T04:00:00-04:00'
    data.hostUtcOffsetMinutes = -240
    data.hostOffsets = [
      { since: '2027-03-13T00:00:00Z', minutes: -300 },
      { since: '2027-03-14T07:00:00Z', minutes: -240 },
    ]
    data.occurrences = [
      { ...plan('q1', '2027-03-14T03:00:00-04:00'), plannedWall: '2027-03-14T02:15:00' },
      { ...plan('q1', '2027-03-14T03:00:00-04:00'), plannedWall: '2027-03-14T02:30:00' },
    ] as never
    data.missed = [
      {
        queueId: 'q1',
        reason: 'timed',
        plannedAt: '2027-03-14T03:00:00-04:00',
        plannedWall: '2027-03-14T02:15:00',
        cause: 'merged',
      },
    ]
    data.runs = [
      {
        taskId: 'gap',
        queueId: 'q1',
        trigger: 'timed',
        plannedAt: '2027-03-14T03:00:00-04:00',
        plannedWall: '2027-03-14T02:30:00',
        startedAt: '2027-03-14T03:00:30-04:00',
        endedAt: '2027-03-14T03:05:00-04:00',
        status: 'success',
        scripts: [],
      },
    ] as never
    const range = queryRange('today', 0, Date.parse(data.now), -240)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    const blocks = view.rows.flatMap(row => row.blocks)

    expect(blocks.filter(b => b.kind === 'plan')).toEqual([])
    const run = blocks.find(b => b.kind === 'run')!
    expect([run.planCount, run.earliestPlannedWall]).toEqual([2, '2027-03-14T02:15:00'])
    expect(view.missedPlans).toEqual([])
  })

  it('matches slots the timer dispatched together after waking up', () => {
    const data = sample()
    data.occurrences = [
      plan('q1', '2026-12-07T08:00:00+08:00'),
      plan('q1', '2026-12-07T08:05:00+08:00'),
    ] as never
    data.runs = [
      {
        taskId: 'wake',
        queueId: 'q1',
        trigger: 'timed',
        plannedAt: '2026-12-07T08:05:00+08:00',
        startedAt: '2026-12-07T08:07:00+08:00',
        endedAt: '2026-12-07T08:40:00+08:00',
        status: 'success',
        scripts: [],
      },
    ] as never
    data.recordingSince = '2026-12-07T00:00:00+08:00'
    data.uptime = [{ start: '2026-12-07T00:00:00+08:00', end: '2026-12-07T10:00:00+08:00' }]
    // 定时器把 08:00 记为并入 08:05 一起派发
    data.missed = [
      { queueId: 'q1', reason: 'timed', plannedAt: '2026-12-07T08:00:00+08:00', cause: 'merged' },
    ]
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    expect(view.rows[0].blocks.map(b => b.kind)).toEqual(['run'])
    expect(view.plannedCount).toBe(2)
    expect(view.missedPlans).toEqual([])

    // 定时器记下 08:00 被挡住时，不拿 08:05 的运行顶替
    data.missed = [
      { queueId: 'q1', reason: 'timed', plannedAt: '2026-12-07T08:00:00+08:00', cause: 'blocked' },
    ]
    const blocked = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    expect(blocked.missedPlans.map(b => b.miss)).toEqual(['blocked'])

    // 记了合并却没有那次运行：标 unknown，不计入没运行
    data.missed = [
      { queueId: 'q1', reason: 'timed', plannedAt: '2026-12-07T08:00:00+08:00', cause: 'merged' },
    ]
    data.runs = []
    const lost = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    expect(lost.rows[0].blocks.map(b => b.miss)).toEqual(['unknown', 'unknown'])
    expect(lost.missedPlans).toEqual([])
  })

  it('does not let a later slot stand in for one the timer never saw', () => {
    // 08:00 时 AUTO-MAS 没开，08:04 普通启动，08:05 只派发后一班：08:00 没有合并记录
    const data = sample()
    data.occurrences = [
      plan('q1', '2026-12-07T08:00:00+08:00'),
      plan('q1', '2026-12-07T08:05:00+08:00'),
    ] as never
    data.runs = [
      {
        taskId: 'later',
        queueId: 'q1',
        trigger: 'timed',
        plannedAt: '2026-12-07T08:05:00+08:00',
        startedAt: '2026-12-07T08:05:02+08:00',
        endedAt: '2026-12-07T08:40:00+08:00',
        status: 'success',
        scripts: [],
      },
    ] as never
    data.recordingSince = '2026-12-07T00:00:00+08:00'
    data.uptime = [
      { start: '2026-12-07T00:00:00+08:00', end: '2026-12-07T07:00:00+08:00' },
      { start: '2026-12-07T08:04:00+08:00', end: '2026-12-07T10:00:00+08:00' },
    ]
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    expect(view.rows[0].blocks.map(b => b.kind)).toEqual(['plan', 'run'])
    expect(view.missedPlans.map(b => b.miss)).toEqual(['offline'])
  })

  it('pairs timer records with the exact planned minute', () => {
    // 07:59 检查后睡到 08:10：08:00 放弃，08:01 与 08:05 合并派发
    const data = sample()
    data.occurrences = [
      plan('q1', '2026-12-07T08:00:00+08:00'),
      plan('q1', '2026-12-07T08:01:00+08:00'),
      plan('q1', '2026-12-07T08:05:00+08:00'),
    ] as never
    data.missed = [
      { queueId: 'q1', reason: 'timed', plannedAt: '2026-12-07T08:00:00+08:00', cause: 'late' },
      { queueId: 'q1', reason: 'timed', plannedAt: '2026-12-07T08:01:00+08:00', cause: 'merged' },
    ]
    data.runs = [
      {
        taskId: 'wake',
        queueId: 'q1',
        trigger: 'timed',
        plannedAt: '2026-12-07T08:05:00+08:00',
        startedAt: '2026-12-07T08:10:41+08:00',
        endedAt: '2026-12-07T08:40:00+08:00',
        status: 'success',
        scripts: [],
      },
    ] as never
    data.recordingSince = '2026-12-07T00:00:00+08:00'
    data.uptime = [{ start: '2026-12-07T00:00:00+08:00', end: '2026-12-07T10:00:00+08:00' }]
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    expect(view.rows[0].blocks.map(b => [b.kind, b.miss ?? null])).toEqual([
      ['plan', 'late'],
      ['run', null],
    ])
    // 08:01 与 08:05 并成一次派发：等待段从最早的 08:01 算起，08:00 那班没有并进来
    const wake = view.rows[0].blocks[1]
    expect([wake.planCount, wake.earliestPlannedMs, wake.lateMinutes]).toEqual([
      2,
      Date.parse('2026-12-07T08:01:00+08:00'),
      6,
    ])
    expect(wake.wait!.left).toBeCloseTo((481 / 1440) * 100)
    expect(view.plannedCount).toBe(3)
    expect(view.missedPlans.map(b => b.miss)).toEqual(['late'])
  })

  it('trusts the run record over the current weekday settings for past runs', () => {
    // 08:00 跑了 MAA；之后取消了队列项的周一执行，现在的设置会把两项都算作跳过
    const skippedNow = (scripts: object[]) => {
      const data = sample()
      data.occurrences = [plan('q1', '2026-12-07T08:00:00+08:00', ['i1', 'i2'])] as never
      data.runs = [{ ...data.runs![0], scripts }] as never
      const range = queryRange('today', 0, NOW, UTC8)
      const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
      const run = view.rows[0].blocks.find(b => b.kind === 'run')!
      return [run.runNames, run.skippedNames]
    }
    const ran = { spanId: 's', startedAt: '', status: 'success', users: [] }
    // 按托管 ID 对上（托管改过名也认得出），没有 ID 时按名称
    expect(skippedNow([{ ...ran, scriptId: 's1', name: 'MAA 旧名' }])).toEqual([
      ['MAA 旧名'],
      ['ZZZ'],
    ])
    expect(skippedNow([{ ...ran, name: 'MAA' }])).toEqual([['MAA'], ['ZZZ']])
  })

  it('does not count slots the schedule did not have back then', () => {
    // 前一天 09:00 时没开；这一班是之后才加的，按现在的配置推算出来
    const data = sample()
    data.occurrences = [
      { ...plan('q2', '2026-12-07T03:00:00+08:00'), scheduledThen: true },
      { ...plan('q2', '2026-12-07T04:00:00+08:00'), scheduledThen: false },
    ] as never
    data.runs = []
    data.recordingSince = '2026-12-07T00:00:00+08:00'
    data.uptime = [{ start: '2026-12-07T06:00:00+08:00', end: '2026-12-07T10:00:00+08:00' }]
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    expect(view.rows[1].blocks.map(b => b.miss)).toEqual(['offline', 'unscheduled'])
    expect(view.missedPlans.map(b => b.miss)).toEqual(['offline'])
    expect(view.stats.find(stat => stat.queueId === 'q2')).toMatchObject({
      planned: 1,
      missed: 1,
    })
    expect(view.plannedCount).toBe(1)
    expect(view.referencePlans).toBe(1)

    // 收起参考计划：不画按现在配置推算的那一班，统计不变
    const folded = buildTimeline(data, 'today', range.firstDayIndex, 1, label, null, false)
    expect(folded.rows[1].blocks.map(b => b.miss)).toEqual(['offline'])
    expect(folded.missedPlans.map(b => b.miss)).toEqual(['offline'])
    expect(folded.plannedCount).toBe(1)
    expect(folded.referencePlans).toBe(1)
  })

  it('draws no wait for runs that started on time or have no plan', () => {
    const data = sample()
    data.runs = [
      { ...data.runs![0], startedAt: '2026-12-07T08:01:00+08:00' },
      { ...data.runs![1], plannedAt: null, trigger: 'manual' },
    ] as never
    const range = queryRange('today', 0, NOW, UTC8)
    const view = buildTimeline(data, 'today', range.firstDayIndex, 1, label)
    const runs = view.rows.flatMap(row => row.blocks).filter(b => b.kind === 'run')
    expect(runs.map(b => b.wait)).toEqual([null, null])
  })
})

describe('hour window', () => {
  it('keeps at least two hours and stays inside the day', () => {
    expect(clampWindow(5, 5)).toEqual({ from: 5, to: 7 })
    expect(clampWindow(23, 24)).toEqual({ from: 22, to: 24 })
    expect(clampWindow(30, -3)).toEqual({ from: 0, to: 24 })
  })

  it('centers on now and slides at the ends of the day', () => {
    expect(windowAround(5 * 60 + 32, 6)).toEqual({ from: 2, to: 8 })
    expect(windowAround(60, 6)).toEqual({ from: 0, to: 6 })
    expect(windowAround(23 * 60 + 30, 6)).toEqual({ from: 18, to: 24 })
  })

  it('maps whole-day percentages into the window', () => {
    const window = { from: 6, to: 12 }
    expect(zoomLeft(25, window)).toBe(0)
    expect(zoomLeft(50, window)).toBe(100)
    expect(zoomLeft(37.5, window)).toBe(50)
    expect(zoomWidth(12.5, window)).toBe(50)
    expect(zoomLeft(25, FULL_DAY)).toBe(25)
    expect(isFullDay(FULL_DAY)).toBe(true)
  })

  it('ticks every hour on long windows and every half hour on short ones', () => {
    const day = axisTicks(FULL_DAY)
    expect(day).toHaveLength(25)
    expect(day[1]).toMatchObject({ label: '01:00', minor: true })
    expect(day[2]).toMatchObject({ label: '02:00', minor: false })
    const short = axisTicks({ from: 4, to: 8 })
    expect(short.map(tick => tick.label)).toEqual([
      '04:00',
      '04:30',
      '05:00',
      '05:30',
      '06:00',
      '06:30',
      '07:00',
      '07:30',
      '08:00',
    ])
    expect(short[1]).toMatchObject({ minor: true, left: 12.5 })
    expect(axisTicks({ from: 0, to: 12 }).every(tick => !tick.minor)).toBe(true)
  })
})
