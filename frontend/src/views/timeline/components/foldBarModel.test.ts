import { describe, expect, it } from 'vite-plus/test'
import { at, item, live, plan, project, queue, running, slot, task } from '../engine/testKit'
import type { LaneView } from '../context'
import { miniBlocks, nextRun } from './foldBarModel'

describe('时间轴收起来剩的那一条', () => {
  const now = at(12)
  const { runs } = project(
    plan(
      queue('日常', [item('a', 'emu:1', 60), item('b', 'emu:1', 30)], { slots: [slot(11, 30)] }),
      queue('别的行', [item('c', 'emu:2', 30)], { slots: [slot(12, 10)] }),
      queue('跨零点', [item('d', 'emu:3', 120)], { slots: [slot(23)] })
    ),
    live(now, {
      tasks: [task('日常', at(11, 30), [running('a', 'emu:1', 60, at(11, 30))])],
    }),
    at(24, 0, 1)
  )
  const lanes = ['emu:1', 'emu:2', 'emu:3'].map(
    id => ({ id, color: '#000', runs: runs.filter(run => run.lane === id) }) as LaneView
  )

  it('只画今天的，跨零点的画到半夜', () => {
    const blocks = miniBlocks(lanes, now)
    expect(blocks.every(block => block.left >= 0 && block.left + block.width <= 100.001)).toBe(true)
    const late = blocks.filter(block => block.top === Math.max(...blocks.map(one => one.top)))
    expect(late).toHaveLength(1)
    expect(late[0]!.left + late[0]!.width).toBeCloseTo(100)
  })

  it('下一个是所有行里最先开始的，正在跑的不算', () => {
    expect(nextRun(runs, now)?.itemId).toBe('c')
    // 块十几秒才算一次，「现在」比真的晚，刚起来的开始时刻会在它后面
    expect(nextRun(runs, at(11, 29))?.itemId).toBe('c')
  })
})
