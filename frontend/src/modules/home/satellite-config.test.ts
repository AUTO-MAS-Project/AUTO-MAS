import { describe, expect, it } from 'vite-plus/test'
import { buildOrbitModules, orbitKeysByScriptId } from './satellite-config'
import { collectSatelliteStatuses } from './useSatelliteStatus'

const t = (key: string) => (key === 'core.home.game.arknights' ? '明日方舟' : key)

describe('游戏卫星', () => {
  it('按插件声明展示内置游戏，无需先创建托管，也不使用专项身份作为游戏身份', () => {
    const declarations = [{ scriptKey: 'CustomRunner', activityGame: 'arknights' }]
    const modules = buildOrbitModules([], declarations, t)
    expect(modules.map(({ game, label, scriptIds }) => ({ game, label, scriptIds }))).toEqual([
      { game: 'arknights', label: '明日方舟', scriptIds: [] },
    ])
    expect(
      buildOrbitModules([{ uid: 's', type: 'CustomRunner', activityGame: 'arknights' }], [], t)
    ).toEqual([])
  })

  it('同游戏的不同专项共用卫星，并汇总两者的托管状态', () => {
    const modules = buildOrbitModules(
      [
        { uid: 'a', type: 'RunnerA' },
        { uid: 'b', type: 'RunnerB' },
      ],
      [
        { scriptKey: 'RunnerA', activityGame: 'arknights' },
        { scriptKey: 'RunnerB', activityGame: 'arknights' },
      ],
      t
    )
    expect(modules).toHaveLength(1)
    expect(modules[0].scriptIds).toEqual(['a', 'b'])
    const status = collectSatelliteStatuses(
      [
        { scriptId: 'a', scriptType: 'RunnerA', scheduled: true },
        {
          scriptId: 'b',
          scriptType: 'RunnerB',
          lastRunAt: '2026-12-13T00:00:00Z',
          lastFailed: true,
        },
      ],
      orbitKeysByScriptId(modules)
    )
    expect(status.get('arknights')).toEqual({ scheduled: true, lastFailed: true })
  })
})
