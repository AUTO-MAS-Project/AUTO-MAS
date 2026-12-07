import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { useGameTriggers } from './useGameTriggers'

const { write, result, track } = vi.hoisted(() => ({
  write: vi.fn(),
  result: vi.fn(),
  track: vi.fn(),
}))
vi.mock('@/api', () => ({
  Service: {
    writeConfigTriggerApiConfigTriggersWritePost: write,
    getConfigTriggerResultApiConfigTriggersResultPost: result,
  },
}))
vi.mock('@tanstack/vue-query', () => ({
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/services/configUiSync', () => ({ useConfigQuery: vi.fn() }))
vi.mock('@/utils/environment', () => ({ isDevelopmentEnvironment: false }))

const row = {
  uid: 'game',
  type: { type: 'avd', name: 'AVD', kind: 'emulator', configType: 'avd' },
  document: {},
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('window', {
    electronAPI: { analytics: { getContext: async () => 1, trackEvent: track } },
  })
})
afterEach(() => vi.unstubAllGlobals())

it('拒单没有任务标识，只记录受理结果', async () => {
  write.mockResolvedValue({ code: 409, message: '环境变更中' })
  await expect(useGameTriggers().run(row, row.uid, 'open')).rejects.toThrow('环境变更中')
  expect(result).not.toHaveBeenCalled()
  expect(track).toHaveBeenCalledTimes(1)
  expect(track).toHaveBeenCalledWith(1, {
    name: 'game_operation_result',
    props: expect.objectContaining({ outcome: 'rejected' }),
  })
})

it('已受理的任务仍报告观察到的终态', async () => {
  write.mockResolvedValue({ code: 200, data: 'task' })
  result.mockResolvedValue({ code: 200, data: { state: 'cancelled' } })
  await useGameTriggers().run(row, row.uid, 'open')
  expect(result).toHaveBeenCalledWith({ taskId: 'task' })
  expect(track).toHaveBeenCalledTimes(2)
  expect(track).toHaveBeenNthCalledWith(1, 1, {
    name: 'game_operation_result',
    props: expect.objectContaining({ outcome: 'accepted' }),
  })
  expect(track).toHaveBeenNthCalledWith(2, 1, {
    name: 'game_operation_observed_finished',
    props: expect.objectContaining({ outcome: 'cancelled' }),
  })
})
