import { describe, expect, it } from 'vite-plus/test'
import type { RunRecord } from '@/api'
import { pastRuns } from './records'

const at = (minute: number) => new Date(minute * 60_000).toISOString()
const record = (more: Partial<RunRecord>): RunRecord => ({
  recordId: 'r1',
  taskId: 't1',
  queueId: 'q',
  queueItemId: 'i1',
  scriptId: 's1',
  scriptName: '原神',
  scriptFile: null,
  lane: 'main',
  trigger: 'timed',
  users: [],
  acceptedAt: at(600),
  dueAt: at(600),
  startedAt: at(601),
  endedAt: at(620),
  status: 'done' as RunRecord['status'],
  ...more,
})
const read = (...records: Partial<RunRecord>[]) =>
  pastRuns(records.map(record), instant => Date.parse(instant) / 60_000)

describe('起止记录换成跑过的块', () => {
  it('每个账号的结果和起止都带着，后来删掉的账号也认得出', () => {
    const [run] = read({
      users: [
        { id: 'u1', name: '甲', status: '完成', startedAt: at(601), endedAt: at(613) },
        { id: 'u2', name: '乙', status: '等待', startedAt: null, endedAt: null },
      ],
    })
    expect(run).toMatchObject({ recorded: true, start: 601, end: 620 })
    expect(run.accounts).toEqual([
      { id: 'u1', name: '甲', status: '完成', start: 601, end: 613 },
      { id: 'u2', name: '乙', status: '等待', start: null, end: null },
    ])
  })

  it('排过队的带着原定几点，算哪一轮照旧看受理时刻', () => {
    const [queued] = read({ plannedAt: at(590) })
    expect(queued).toMatchObject({ planned: 590, occurrence: 600, round: 'q@600/timed' })
  })

  it('没跑起来就失败、停止的，画在轮到它的那一刻', () => {
    const missing = { startedAt: null, endedAt: at(640) }
    const [failed] = read({ ...missing, status: 'failed' as RunRecord['status'] })
    expect(failed).toMatchObject({ state: 'failed', start: 600, end: 600 })
    const [cut] = read({ interrupted: true, status: 'failed' as RunRecord['status'] })
    expect(cut).toMatchObject({ state: 'failed', interrupted: true, end: 620 })
    const [stopped] = read({ ...missing, dueAt: null, status: 'stopped' as RunRecord['status'] })
    expect(stopped).toMatchObject({ state: 'stopped', start: 640, end: 640 })
  })

  it('脚本文件归到它那条队列的那一块，运行前还是运行后看 fileRole；同一刻定时、循环各受理一次，分得开', () => {
    const file = { queueItemId: null, scriptId: null, scriptFile: 'D:\\a.bat', lane: 'bg:1' }
    const [timed, cycle] = read(
      { ...file, recordId: 'a', taskId: 'a' },
      { ...file, recordId: 'b', taskId: 'b', trigger: 'cycle', startedAt: at(602) }
    )
    expect(timed).toMatchObject({ itemId: 'q/before', file: 'D:\\a.bat' })
    expect(read({ ...file, fileRole: 'after' as never })[0].itemId).toBe('q/after')
    expect(timed.key).not.toBe(cycle.key)
  })
})
