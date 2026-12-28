import { describe, expect, it } from 'vite-plus/test'
import { at, run } from '../model/editFixtures'
import { findGlue, findJumps, roundHeads, stackRuns } from './roundMarks'

const seatsOf = (...runs: ReturnType<typeof run>[]) =>
  Object.fromEntries(
    [...stackRuns(runs)].map(([key, { row, rows }]) => [key.split('@')[0], `${row}/${rows}`])
  )

describe('同一行里同时跑的', () => {
  it('连成一片的几块按同时最多几个分层，空出来的层接着用', () => {
    expect(
      seatsOf(
        run('a', at(19), at(20)),
        run('b', at(19, 30), at(20, 30)),
        run('c', at(20), at(21)),
        run('d', at(21), at(22))
      )
    ).toEqual({ a: '0/2', b: '1/2', c: '0/2' })
  })

  it('不同行的、前后脚只差几秒的不算', () => {
    expect(
      seatsOf(
        run('a', at(19), at(20) + 0.05),
        run('b', at(20), at(21)),
        run('c', at(19), at(21), { lane: 'bg:1' })
      )
    ).toEqual({})
  })

  it('同一轮的放在同一层，粘着的两块还连着', () => {
    const round = { round: 'x', queueId: 'x' }
    const runs = [
      run('a', at(19), at(20)),
      run('b', at(19), at(20), round),
      run('c', at(20), at(21), { ...round, index: 1 }),
      run('d', at(19, 50), at(21)),
    ]
    const seats = stackRuns(runs)
    expect(seats.get(runs[2].key)?.row).toBe(seats.get(runs[1].key)?.row)
    expect(findGlue(runs, seats).left.has(runs[2].key)).toBe(true)
  })
})

it('一轮由第一个托管代表，触发方式画在最前面粘着的脚本文件上', () => {
  const round = { round: 'x', queueId: 'x' }
  const runs = [
    run('x/before', at(19), at(19, 5), {
      ...round,
      scriptId: null,
      file: 'a.bat',
      loopFrom: at(17),
    }),
    run('gi', at(19, 5), at(20), { ...round, index: 1 }),
  ]
  expect(roundHeads(runs).get('x')).toMatchObject({
    lead: runs[1],
    first: runs[0],
    loopFrom: at(17),
  })
})

it('前后两块不在一行的要连线，隔几分钟接在另一条后面的也算', () => {
  const file = run('x/before', at(19), at(19, 5), {
    round: 'x',
    scriptId: null,
    file: 'a.bat',
    lane: 'bg:1',
  })
  const own = run('gi', at(19, 5), at(20), { round: 'x', index: 1 })
  const next = run('ef', at(20, 10), at(21), { lane: 'emu:1', followFrom: at(20) })
  expect(
    findJumps([file, own, next], ({ itemId }) => (itemId === 'ef' ? 'gi' : undefined))
  ).toEqual([
    { from: file, to: own, follows: false },
    { from: own, to: next, follows: true },
  ])
})
