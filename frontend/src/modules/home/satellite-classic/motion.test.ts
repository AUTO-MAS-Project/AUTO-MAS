import { describe, expect, it } from 'vite-plus/test'
import { SATELLITE_CONFIG } from './config'
import { getOrbitLayout } from './motion'
import { getGalaxyLayout, getOrbitIcon, ICON_FADE_MS } from '../satellite/orbitLayout'

describe.each([
  [
    '经典',
    (total: number) => {
      const { rolls, slots } = getOrbitLayout(total)
      return { ringCount: rolls.length, slots }
    },
  ],
  ['3D 星系', getGalaxyLayout],
] as const)('%s 卫星轨道', (_, layout) => {
  it.each([
    [0, [0]],
    [6, [6]],
    [7, [4, 3]],
    [8, [4, 4]],
    [9, [5, 4]],
    [10, [5, 5]],
    [11, [6, 5]],
    [12, [6, 6]],
    [13, [6, 6]],
  ] as const)('%i 枚图标按轨道均分，最多同时显示十二枚', (total, expected) => {
    const { ringCount, slots } = layout(total)
    expect(
      Array.from({ length: ringCount }, (_, i) => slots.filter(slot => slot.ring === i).length)
    ).toEqual(expected)
  })

  it.each([12, 13, 14, 25])('%i 枚图标在远端依次轮换，不重复、不漏项', total => {
    const { slots } = layout(total)
    const visible = (time: number) =>
      slots.map(({ baseAngle }, index) => getOrbitIcon(index, baseAngle, total, time).primary)
    let previous = visible(0)
    expect(previous).toEqual(Array.from({ length: 12 }, (_, i) => i))
    const entered: number[] = []
    for (let t = 100; t <= 3 * SATELLITE_CONFIG.orbitPeriodMs; t += 100) {
      const current = visible(t)
      expect(new Set(current).size).toBe(12)
      const changes = current.filter((id, i) => id !== previous[i])
      expect(changes.length).toBeLessThanOrEqual(1)
      entered.push(...changes)
      previous = current
    }
    if (total === 12) {
      expect(entered).toEqual([])
    } else {
      expect(entered.length).toBeGreaterThanOrEqual(total)
      expect(entered).toEqual(entered.map((_, i) => (12 + i) % total))
    }
  })

  it('远端交接连续，首轮和回绕时都同时显示两张图标', () => {
    const { slots } = layout(14)
    for (const [i, slot] of slots.entries()) {
      const first = (0.25 - slot.baseAngle / (2 * Math.PI)) * SATELLITE_CONFIG.orbitPeriodMs
      for (const lap of [0, 1, 10]) {
        const mid = first + lap * SATELLITE_CONFIG.orbitPeriodMs
        const next = (i + (lap + 1) * 12) % 14
        const weights = [-0.5, -0.25, 0, 0.25, 0.5].map(offset => {
          const { primary, weight } = getOrbitIcon(
            i,
            slot.baseAngle,
            14,
            mid + offset * ICON_FADE_MS
          )
          return primary === next ? 1 - weight : weight
        })
        expect(weights[0]).toBeCloseTo(0)
        expect(weights[1]).toBeGreaterThan(0)
        expect(weights[1]).toBeLessThan(0.5)
        expect(weights[2]).toBeCloseTo(0.5)
        expect(weights[3]).toBeCloseTo(1 - weights[1])
        expect(weights[4]).toBeCloseTo(1)
      }
    }
    expect(getOrbitIcon(0, 0, 12, 4000).weight).toBe(0)
  })
})
