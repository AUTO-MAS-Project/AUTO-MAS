import { expect, it } from 'vite-plus/test'
import { nextRunAfter } from './cycleNextRun'

const at = (hour: number, minute = 0) =>
  new Date(Date.UTC(2026, 11, 24, hour, minute)).toISOString()
const now = Date.parse(at(3))
const cycle = {
  IntervalMinutes: 240,
  IntervalAnchor: 'finish',
  // 02:30 跑完的
  NextRunAtOverride: at(6, 30),
} as const

it('从跑完算起的，改了间隔下次跟着挪，不早于现在；改回从开始算就交还给后端推算', () => {
  expect(nextRunAfter(cycle, { IntervalMinutes: 60 }, now)).toEqual({
    NextRunAtOverride: at(3, 30),
  })
  expect(nextRunAfter(cycle, { IntervalMinutes: 10 }, now)).toEqual({ NextRunAtOverride: at(3) })
  expect(nextRunAfter(cycle, { IntervalAnchor: 'start' }, now)).toEqual({ NextRunAtOverride: null })
})

it('正跑着的，下次是后端占位的，改间隔不动它', () => {
  const held = { ...cycle, IntervalMinutes: 30, NextRunAtOverride: at(3, 8) }
  expect(nextRunAfter(held, { IntervalMinutes: 20 }, now)).toEqual({})
  expect(nextRunAfter(held, { IntervalMinutes: 60 }, now)).toEqual({})
})

it('从开始算起的后端自己会推，用户指定的下次不动', () => {
  const manual = { ...cycle, IntervalAnchor: 'start' } as const
  expect(nextRunAfter(manual, { IntervalMinutes: 60 }, now)).toEqual({})
  expect(nextRunAfter(manual, { IntervalAnchor: 'finish' }, now)).toEqual({})
  expect(nextRunAfter({ ...cycle, NextRunAtOverride: null }, { IntervalMinutes: 60 }, now)).toEqual(
    {}
  )
})
