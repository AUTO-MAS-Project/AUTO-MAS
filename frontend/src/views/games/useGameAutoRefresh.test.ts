// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, ref, shallowRef } from 'vue'
import { testView } from '../../../tests/vueRenderer'
import { TriggerUiState } from '@/api'
import { displayGameRow, refreshIdleGame, runGameOperation } from '@/shared/services/gameOperations'
import type { GameRow } from '@/types/games'
import { useGameAutoRefresh } from './useGameAutoRefresh'

const refreshAutomatically = vi.fn(async (row: GameRow) => row.uid)
const refreshSnapshot = vi.fn()
vi.mock('@/shared/composables/useGameTriggers', () => ({
  useGameTriggers: () => ({ refreshAutomatically, refreshSnapshot }),
}))

function game(uid: string, busy = false): GameRow {
  const refresh = {
    field: 'refresh',
    editable: !busy,
    state: busy ? TriggerUiState.BUSY : TriggerUiState.IDLE,
    cancellable: busy,
  }
  return {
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
    document: { ui: { hints: { action: [refresh] } } },
  }
}

it.each([true, false])(
  '慢刷新两秒后恢复取消入口且不补发手动操作（已收到忙态：%s）',
  async notified => {
    vi.useFakeTimers()
    const snapshot = shallowRef(game('a'))
    const rows = computed(() => [displayGameRow(snapshot.value)])
    const receiveBusy = () => {
      snapshot.value = game('a', true)
    }
    refreshSnapshot.mockImplementation(receiveBusy)
    refreshAutomatically.mockImplementationOnce(
      () => new Promise(resolve => setTimeout(() => resolve('a'), 2500))
    )
    let operations!: ReturnType<typeof useGameAutoRefresh>
    const view = testView(
      defineComponent(() => {
        operations = useGameAutoRefresh(rows, ref('a'))
        return () => null
      })
    )
    const manual = vi.fn(async () => 'sent')
    try {
      view.mount()
      if (notified) receiveBusy()
      await vi.advanceTimersByTimeAsync(1800)
      const waiting = runGameOperation('a', manual).catch(error => error)
      await vi.advanceTimersByTimeAsync(199)
      expect(operations.value.has('a')).toBe(false)
      expect(manual).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1)
      expect(refreshSnapshot).toHaveBeenCalledTimes(notified ? 0 : 1)
      expect(operations.value.get('a')).toMatchObject([{ field: 'refresh', cancellable: true }])
      expect(await waiting).toBeInstanceOf(Error)
      await expect(runGameOperation('a', manual)).rejects.toThrow()
      await vi.advanceTimersByTimeAsync(500)
      snapshot.value = game('a')
      expect(manual).not.toHaveBeenCalled()
      await expect(runGameOperation('a', manual)).resolves.toBe('sent')
    } finally {
      view.app.unmount()
      refreshAutomatically.mockClear()
      refreshSnapshot.mockReset()
      vi.useRealTimers()
    }
  }
)

it('短刷新结束后只执行一次等待的操作，其他游戏无需等待', async () => {
  vi.useFakeTimers()
  const sent: string[] = []
  const send = async (uid: string) => runGameOperation(uid, async () => sent.push(uid))
  try {
    const pending = refreshIdleGame(
      game('a'),
      () => new Promise(resolve => setTimeout(resolve, 500)),
      vi.fn()
    )
    const waiting = send('a')
    await send('b')
    expect(sent).toEqual(['b'])
    await vi.advanceTimersByTimeAsync(500)
    await Promise.all([pending, waiting])
    expect(sent).toEqual(['b', 'a'])
  } finally {
    vi.useRealTimers()
  }
})

it('当前游戏每秒刷新，其他游戏每十秒刷新，操作和托管只暂停所属游戏', async () => {
  vi.useFakeTimers()
  const activeKey = ref('a')
  const rows = shallowRef([game('a'), game('b')])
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
