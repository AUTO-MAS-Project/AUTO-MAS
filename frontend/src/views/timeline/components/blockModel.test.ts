import { describe, expect, it } from 'vite-plus/test'
import { DAY } from '../model/clock'
import { at, item, loop, queue, run, slot } from '../model/editFixtures'
import type { TimelineQueue, TimelineRun } from '../model/types'
import { laneBlocks } from './blockModel'
import type { BlockEnv } from './blockModel'
import { findGlue, roundHeads, stackRuns } from './roundMarks'

const env: BlockEnv = {
  t: (key, named) => [key.split('.').at(-1), ...Object.values(named ?? {})].join(),
  time: String,
  when: String,
  stateOf: ({ state }) => state,
  now: at(20),
  scale: 3.6,
  laneHeight: 84,
  left: 0,
  width: 7 * DAY * 3.6,
  weekEnd: 7 * DAY,
  x: minute => minute * 3.6,
  nameOf: ({ scriptId, file }) => scriptId ?? file ?? '',
  isFresh: () => false,
  isPaused: () => false,
  queueOf: () => undefined,
  headOf: () => undefined,
  idOf: ({ key }) => key,
  selectedKey: null,
  selectedItemId: null,
  dragging: new Set(),
  glued: { left: new Set(), right: new Set() },
  seats: new Map(),
  gaps: [],
}
const draw = (part: Partial<TimelineRun>) =>
  laneBlocks([run('gi', at(19), at(19, 45), part)], env)[0]

/** 前台那一行上画出来的几块 */
function drawAll(runs: TimelineRun[], own?: TimelineQueue) {
  const [heads, seats] = [roundHeads(runs), stackRuns(runs)]
  return laneBlocks(
    runs.filter(({ lane }) => lane === 'main'),
    {
      ...env,
      seats,
      glued: findGlue(runs, seats),
      headOf: ({ round }) => heads.get(round),
      queueOf: () => own,
    }
  )
}

describe('时间轴上的块', () => {
  it('没开跑就失败的，从到点那一刻起照最小宽度画', () => {
    const block = draw({ state: 'failed', taskId: 't', start: null, end: at(19) })
    expect(block).toMatchObject({ x: at(19) * 3.6, width: 26 })
    expect(draw({ state: 'stopped', taskId: 't', start: null, end: at(19) })?.width).toBe(0)
  })

  it('失败的画宽一点好看见，但不盖住紧跟着又跑的那次', () => {
    const failed = run('gi', at(19), at(19, 1), { state: 'failed', key: 'a', round: 'a' })
    const again = (minute: number) =>
      run('gi', at(19, minute), at(19, minute + 1), { state: 'done', key: 'b', round: 'b' })
    const [first, second] = drawAll([failed, again(3)])
    expect(first.width).toBeGreaterThan(3.6)
    expect(first.x + first.width).toBeLessThan(second.x)
    expect(drawAll([failed, again(30)])[0].width).toBe(26)
  })

  it('等的在同一行，写等到几点；等的在别的行，还从到点起用斜纹占住', () => {
    const late = (lane: string) => ({
      due: at(18, 30),
      blockedBy: { scriptId: 'zz', file: null, lane },
    })
    expect(draw(late('main'))).toMatchObject({ noteIcon: 'wait', ghost: null })
    expect(draw(late('emu:1'))?.ghost).toMatchObject({ x: at(18, 30) * 3.6 })
    const power = { ...late('main'), itemId: null, scriptId: null, power: 'Sleep' }
    expect(draw(power)?.ghost).not.toBeNull()
  })

  it('到了点在排队的写等谁、等到几点，挪不了', () => {
    const blockedBy = { scriptId: 'zz', file: null, lane: 'main' }
    const [block] = drawAll([
      run('gi', at(20, 10), at(22), {
        state: 'waiting',
        waitingId: 'w',
        due: at(20),
        blockedBy,
      }),
    ])
    expect(block).toMatchObject({
      note: `waitFor,zz · until,${at(20, 10)}`,
      sealed: true,
      draggable: false,
    })
  })

  it('等的那一段里有别的队列不做的动作，沙漏让到露出来的地方，挤不下就不画', () => {
    const blockedBy = { scriptId: 'zz', file: null, lane: 'emu:1' }
    const power = (start: number, part: Partial<TimelineRun>) =>
      run('gi', start, start + 1, { itemId: null, scriptId: null, power: 'Sleep', ...part })
    const labelAt = (due: number) =>
      drawAll([
        power(due, { round: 'x', key: 'x', queueId: 'x', state: 'skipped', blockedBy, end: due }),
        power(at(22), { due, blockedBy }),
      ])[1].ghost?.label
    const wide = labelAt(at(21))!
    expect(wide).toBeGreaterThan((60 * 3.6) / 2)
    expect(labelAt(at(21, 45))).toBe(0)
  })

  it('窄到只剩一条的不算字，在跑的除外', () => {
    const thin = (state: TimelineRun['state']) => draw({ end: at(19, 3), estimate: 3, state })
    expect(thin('plan')).toMatchObject({ bare: true, label: '', name: '', draggable: true })
    expect(thin('running')).toMatchObject({ bare: false })
    expect(thin('running').label).not.toBe('')
  })

  it('刚开跑的写 1 分，不写 0 分', () => {
    const block = draw({ start: at(19, 59.6), end: at(21), estimate: 60, state: 'running' })
    expect(block.note).toBe('progress,1,60')
  })

  it('接在别的后面又有定时的，到点来的那一场画定时', () => {
    const follow = { queueId: 'zz', minutes: 15 }
    const own = queue('gi', [item('gi', 'main')], { follow, slots: [slot(at(21), { id: 's' })] })
    expect(drawAll([run('gi', at(21), at(22), { slotId: 's' })], own)[0].noteIcon).toBe('clock')
  })

  it('同时跑的上下错开，各占半高，字写成一行', () => {
    const [a, b] = drawAll([run('gi', at(21), at(21, 45)), run('zz', at(21, 20), at(22))])
    expect([a.height, b.height]).toEqual([34, 34])
    expect([a.y, b.y]).toEqual([5, 41])
    expect(b.classes).toContain('half')
  })

  it('隔几分钟接上的，从前一条跑完画虚线，写隔多久', () => {
    const own = queue('gi', [item('gi', 'main')], { follow: { queueId: 'zz', minutes: 15 } })
    const follower = run('gi', at(21, 15), at(22), { trigger: 'cycle', followFrom: at(21) })
    expect(drawAll([follower], own)[0]).toMatchObject({
      noteIcon: 'link',
      link: { kind: 'gap', x: at(21) * 3.6, width: 15 * 3.6 - 2, text: 'gap,15' },
    })
  })

  it('间隔比一轮短的循环，写后面攒着几轮；带运行前脚本的写在托管上', () => {
    const own = queue('gi', [item('gi', 'main')], { loop: loop(20) })
    const round = (n: number): TimelineRun[] => {
      const [due, start] = [at(21) + n * 20, at(21) + n * 60]
      const part = { queueId: 'gi', trigger: 'cycle', occurrence: due, count: 2 } as const
      const blockedBy = n ? { scriptId: 'gi', file: null, lane: 'main' } : null
      const file = { ...part, scriptId: null, file: 'a.bat', lane: 'bg:1', due }
      return [
        run('gi/before', due, due + 1, file),
        run('gi', start, start + 60, { ...part, index: 1, due: due + 1, blockedBy }),
      ]
    }
    const blocks = drawAll([0, 1, 2, 3, 4].flatMap(round), own)
    expect(blocks.slice(0, 3).map(({ note }) => note)).toEqual([
      `${at(21)} · minutes,60`,
      `until,${at(22)} · piled,2`,
      `until,${at(23)} · piled,2`,
    ])
  })
})
