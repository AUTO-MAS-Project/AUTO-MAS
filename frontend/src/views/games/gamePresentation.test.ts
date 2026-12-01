import { describe, expect, it } from 'vite-plus/test'
import type { ActiveTriggerField } from '@/api'
import { gameDevices, type GameRow } from '@/types/games'
import {
  buildTargetOperationsMap,
  deviceReadOnlyFields,
  filterGameTargetRows,
  formatTargetConfigSummary,
  supportsConfigGuard,
  getTargetPriorityBadge,
  resolveEditableDeviceTarget,
  resolveEditableGameTarget,
  shouldShowTargetSearch,
} from './gamePresentation'

function makeRow(uid: string, name: string, overrides?: Partial<GameRow>): GameRow {
  return {
    uid,
    type: {
      type: 'mumu',
      name: 'MuMu 模拟器',
      configType: 'MuMuGameConfig',
      kind: 'emulator',
    },
    document: {
      info: { name, path: `D:\\Emulators\\${uid}\\MuMuManager.exe` },
      ui: { hints: { action: [{ field: 'delete', component: 'button', editable: true }] } },
      devices: {
        order: [{ uid: `${uid}-dev-0`, type: 'MuMuDevice' }],
        data: {
          [`${uid}-dev-0`]: {
            info: { name: `${name}-0`, index: '0', status: 1 },
            ui: {
              hints: {
                action: [{ field: 'delete_instance', component: 'button', editable: true }],
              },
            },
          },
        },
      },
    } as GameRow['document'],
    ...overrides,
  }
}

describe('gamePresentation', () => {
  it('按设备配置与 UI 提示展示扩展信息，隐藏秘密及已有基础列', () => {
    const row = makeRow('game-a', '目标 A')
    const device = gameDevices(row)[0]!
    Object.assign(device.document, { details: { renderer: 'vulkan', hidden: 'secret' } })
    device.document.ui = {
      hints: {
        info: [{ field: 'name', editable: false }],
        details: [
          { field: 'renderer', description: '渲染器', editable: false },
          { field: 'hidden', editable: false, masked: true },
        ],
      },
    }
    expect(deviceReadOnlyFields(device)).toEqual([
      { key: 'details.renderer', field: 'renderer', description: '渲染器', value: 'vulkan' },
    ])
  })
  it('按固定目标 UID 回查可执行目标，原目标被移除后不误删其他目标', () => {
    const targetA = makeRow('game-a', '目标 A')
    const targetB = makeRow('game-b', '目标 B')

    expect(resolveEditableGameTarget([targetA, targetB], 'game-a', 'delete')?.uid).toBe('game-a')
    // 确认框打开期间目标 A 被移除、列表只剩目标 B，必须停止而不是命中 B
    expect(resolveEditableGameTarget([targetB], 'game-a', 'delete')).toBeUndefined()
    // 同一目标已被锁定不可删时同样停止
    const lockedA = makeRow('game-a', '目标 A')
    lockedA.document.ui = {
      hints: { action: [{ field: 'delete', component: 'button', editable: false }] },
    }
    expect(resolveEditableGameTarget([lockedA], 'game-a', 'delete')).toBeUndefined()
  })

  it('按固定目标与设备 UID 回查可执行设备，避免误删其他目标的实例', () => {
    const targetA = makeRow('game-a', '目标 A')
    const targetB = makeRow('game-b', '目标 B')

    expect(
      resolveEditableDeviceTarget([targetA, targetB], 'game-a', 'game-a-dev-0', 'delete_instance')
        ?.uid
    ).toBe('game-a')
    expect(
      resolveEditableDeviceTarget([targetB], 'game-a', 'game-a-dev-0', 'delete_instance')
    ).toBeUndefined()
  })

  it('目标数降到 5 个以内隐藏搜索框时忽略旧关键词，避免把剩余目标藏空', () => {
    const sixTargets = Array.from({ length: 6 }, (_, i) => makeRow(`g-${i}`, `目标 ${i}`))
    expect(shouldShowTargetSearch(sixTargets.length)).toBe(true)
    expect(filterGameTargetRows(sixTargets, '目标 5').map(r => r.uid)).toEqual(['g-5'])

    // 删掉唯一命中的第 6 个目标后，剩余 5 个应全部可见，不能继续被旧关键词“目标 5”藏空
    const fiveTargets = sixTargets.slice(0, 5)
    expect(shouldShowTargetSearch(fiveTargets.length)).toBe(false)
    expect(filterGameTargetRows(fiveTargets, '目标 5').map(r => r.uid)).toEqual([
      'g-0',
      'g-1',
      'g-2',
      'g-3',
      'g-4',
    ])
  })

  it('按目标归属聚合进行中操作，并严格按优先级选出单一状态标', () => {
    const targetA = makeRow('game-a', '目标 A')
    targetA.document.devices!.data!['game-a-dev-0']!.ui = { recovery_pending: true, usage: 'MAA' }
    const triggerOnDevice: ActiveTriggerField = {
      taskId: 'task-1',
      configUid: 'game-a-dev-0',
      group: 'action',
      field: 'open',
      cancelling: false,
    }
    const opsMap = buildTargetOperationsMap([targetA], [triggerOnDevice])
    expect(opsMap.get('game-a')).toHaveLength(1)
    expect(getTargetPriorityBadge(targetA, opsMap.get('game-a'))?.kind).toBe('operating')
    expect(getTargetPriorityBadge(targetA, [])?.kind).toBe('recovery')
  })

  it('配置守卫跟着插件是否下发记录基准提示走，不按 ModAVD 类型隐藏', () => {
    const target = makeRow('game-a', '目标 A', {
      type: { type: 'avd', name: 'ModAVD', configType: 'ModAvdGame', kind: 'emulator' },
    })
    target.document.info = {
      ...target.document.info,
      config_guard: true,
    } as GameRow['document']['info']
    const t = (key: string) => key

    // 已去掉守卫的插件（ModAVD 适配 0.1.2 起）不下发 capture
    expect(supportsConfigGuard(target)).toBe(false)
    expect(formatTargetConfigSummary(target, t)).not.toContain('core.games.summary.configGuard')

    // 仍带守卫的旧插件（0.1.1）下发 capture，开关和摘要都要留着
    target.document.ui!.hints!.action!.push({
      field: 'capture',
      component: 'button',
      editable: true,
    })
    expect(supportsConfigGuard(target)).toBe(true)
    expect(formatTargetConfigSummary(target, t)).toContain('core.games.summary.configGuard')
  })
})
