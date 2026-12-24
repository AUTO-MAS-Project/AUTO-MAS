import type { RunRecord } from '@/api'
import { roundKey, runKey } from '../engine/run'
import { fileItemId } from './fileQueue'
import type { Minute, RunAccount, RunState, RunTrigger, TimelineRun } from './types'

const STATES: ReadonlySet<string> = new Set<RunState>(['done', 'failed', 'stopped', 'skipped'])
const TRIGGERS: ReadonlySet<string> = new Set<RunTrigger>(['manual', 'startup', 'timed', 'cycle'])

const itemIdOf = ({ queueId, queueItemId, scriptFile, fileRole }: RunRecord) =>
  scriptFile && queueId ? fileItemId(queueId, fileRole ?? 'before') : queueItemId

/** 记录换成时间轴上跑过的那几块；key 和在跑的时候一样，看着它跑完选中的不会丢。 */
export function pastRuns(
  records: readonly RunRecord[],
  toMinute: (instant: string) => Minute
): TimelineRun[] {
  const minuteOf = (instant: string | null | undefined) => (instant ? toMinute(instant) : null)
  const accountOf = (user: RunRecord['users'][number]): RunAccount => ({
    id: user.id,
    name: user.name,
    status: user.status,
    start: minuteOf(user.startedAt),
    end: minuteOf(user.endedAt),
  })
  const tasks = new Map<string, RunRecord[]>()
  for (const record of records) {
    const group = tasks.get(record.taskId)
    if (group) group.push(record)
    else tasks.set(record.taskId, [record])
  }
  const runs: TimelineRun[] = []
  for (const group of tasks.values()) {
    const ordered = group.sort(
      (a, b) => Date.parse(a.dueAt ?? a.endedAt) - Date.parse(b.dueAt ?? b.endedAt)
    )
    ordered.forEach((record, index) => {
      const trigger = TRIGGERS.has(record.trigger) ? (record.trigger as RunTrigger) : 'manual'
      const state = STATES.has(record.status) ? (record.status as RunState) : 'done'
      const ended = toMinute(record.endedAt)
      const started = minuteOf(record.startedAt)
      const due = minuteOf(record.dueAt) ?? started ?? ended
      // 没跑起来就结束的画在轮到它的那一刻，不占时间；那天不跑的不画，也没有开始
      const start = started ?? (state === 'skipped' ? null : due)
      const end = started === null ? due : ended
      const occurrence = toMinute(record.acceptedAt)
      const run: TimelineRun = {
        key: '',
        round: roundKey({ ...record, trigger, occurrence }),
        taskId: record.taskId,
        waitingId: null,
        recordId: record.recordId,
        recorded: true,
        queueId: record.queueId,
        itemId: itemIdOf(record),
        scriptId: record.scriptId,
        name: record.scriptName,
        file: record.scriptFile || null,
        power: null,
        lane: record.lane || 'main',
        users: record.users.map(user => user.id),
        accounts: record.users.map(accountOf),
        trigger,
        slotId: null,
        occurrence,
        planned: minuteOf(record.plannedAt),
        index,
        count: ordered.length,
        due,
        start,
        end,
        estimate: end - (start ?? end),
        state,
        interrupted: record.interrupted,
        blockedBy: null,
        loopFrom: null,
        followFrom: null,
      }
      runs.push({ ...run, key: runKey(run) })
    })
  }
  return runs.sort((a, b) => (a.start ?? a.due) - (b.start ?? b.due))
}
