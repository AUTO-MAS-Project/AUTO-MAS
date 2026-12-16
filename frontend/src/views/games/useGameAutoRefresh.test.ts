// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, ref, shallowRef } from 'vue'
import { testView } from '../../../tests/vueRenderer'
import { TriggerUiState } from '@/api'
import type { GameRow } from '@/types/games'
import { useGameAutoRefresh } from './useGameAutoRefresh'

const refreshAutomatically = vi.fn(async (row: GameRow) => row.uid)
vi.mock('@/composables/useGameTriggers', () => ({
  useGameTriggers: () => ({ refreshAutomatically }),
}))

it('当前游戏每秒刷新，其他游戏每十秒刷新，切换后按新选择执行且忙时暂停', async () => {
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
    const idleRows = rows.value
    rows.value = [
      idleRows[0],
      {
        ...idleRows[1],
        document: {
          ui: {
            hints: {
              action: [
                {
                  field: 'open',
                  state: TriggerUiState.BUSY,
                  cancellable: false,
                },
              ],
            },
          },
        },
      },
    ]
    await vi.advanceTimersByTimeAsync(2000)
    expect(requests()).toEqual([])
    rows.value = idleRows
    await vi.advanceTimersByTimeAsync(1000)
    expect(requests()).toEqual(['a', 'b'])
  } finally {
    view.app.unmount()
    vi.useRealTimers()
  }
})
