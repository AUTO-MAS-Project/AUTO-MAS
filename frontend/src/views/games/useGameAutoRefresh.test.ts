// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, ref, shallowRef } from 'vue'
import { testView } from '../../../tests/vueRenderer'
import { TriggerUiState } from '@/api'
import { runGameOperation } from '@/services/gameOperations'
import type { GameRow } from '@/types/games'
import { useGameAutoRefresh } from './useGameAutoRefresh'

const refreshAutomatically = vi.fn(async (row: GameRow) => row.uid)
vi.mock('@/composables/useGameTriggers', () => ({
  useGameTriggers: () => ({ refreshAutomatically }),
}))

it('当前游戏每秒刷新，其他游戏每十秒刷新，操作和托管只暂停所属游戏', async () => {
  vi.useFakeTimers()
  const activeKey = ref('a')
  const rows = shallowRef<GameRow[]>(
    ['a', 'b'].map(uid => ({
      uid,
      type: {
        type: uid,
        configType: uid,
        name: uid,
        kind: 'emulator',
        pluginName: uid,
        defaults: {},
        hints: [],
      },
      document: { ui: { hints: { action: [{ field: 'refresh', editable: true }] } } },
    }))
  )
  const view = testView(
    defineComponent(() => {
      useGameAutoRefresh(rows, activeKey)
      return () => null
    })
  )
  const requests = () => refreshAutomatically.mock.calls.splice(0).map(([row]) => row.uid)
  try {
    view.mount()
    expect(requests()).toEqual(['a', 'b'])
    await vi.advanceTimersByTimeAsync(9000)
    expect(requests()).toEqual(Array(9).fill('a'))
    await vi.advanceTimersByTimeAsync(1000)
    expect(requests()).toEqual(['a', 'b'])
    activeKey.value = 'b'
    await vi.advanceTimersByTimeAsync(9000)
    expect(requests()).toEqual(Array(9).fill('b'))

    // 当前游戏 B 启动设备时，后台游戏 A 仍按期刷新。
    const idleRows = rows.value
    rows.value = [
      idleRows[0],
      {
        ...idleRows[1],
        document: {
          ...idleRows[1].document,
          devices: {
            order: [{ uid: 'b1', type: 'device' }],
            data: {
              b1: { ui: { hints: { action: [{ field: 'open', state: TriggerUiState.BUSY }] } } },
            },
          },
        },
      },
    ]
    await vi.advanceTimersByTimeAsync(2000)
    expect.soft(requests()).toEqual(['a'])

    // 后台游戏 A 被托管占用时，当前游戏 B 恢复每秒刷新。
    rows.value = [
      {
        ...idleRows[0],
        document: { ui: { ...idleRows[0].document.ui, in_use: true } },
      },
      idleRows[1],
    ]
    await vi.advanceTimersByTimeAsync(10000)
    expect.soft(requests()).toEqual(Array(10).fill('b'))

    // B 的手动操作还未回写快照，已释放的 A 仍可恢复刷新。
    rows.value = idleRows
    await runGameOperation('b', () => vi.advanceTimersByTimeAsync(1000))
    expect.soft(requests()).toEqual(['a'])
    await vi.advanceTimersByTimeAsync(1000)
    expect(requests()).toEqual(['b'])
  } finally {
    view.app.unmount()
    vi.useRealTimers()
  }
})
