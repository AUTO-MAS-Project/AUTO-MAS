import { afterEach, describe, expect, it, vi } from 'vite-plus/test'

const api = vi.hoisted(() => ({
  queues: vi.fn(),
  scripts: vi.fn(),
  items: vi.fn(),
  users: vi.fn(),
}))
vi.mock('@/api', async importOriginal => {
  const actual = await importOriginal<typeof import('@/api')>()
  return {
    ...actual,
    GetService: {
      getQueuesApiQueueGetPost: api.queues,
      getScriptApiScriptsGetPost: api.scripts,
      getItemApiQueueItemGetPost: api.items,
      getUserApiScriptsUserGetPost: api.users,
    },
  }
})
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
import { queryClient } from '@/services/queryClient'
import { fetchTaskScope, fetchTaskTargetSnapshot } from './useTaskOptions'

afterEach(() => {
  queryClient.clear()
  vi.clearAllMocks()
})

describe('任务配置读取', () => {
  it('队列引用不存在的托管时明确报错，不跳过该队列项', async () => {
    api.queues.mockResolvedValue({ code: 200, index: [{ uid: 'q' }], data: {} })
    api.scripts.mockResolvedValue({ code: 200, index: [], data: {} })
    api.items.mockResolvedValue({
      code: 200,
      index: [{ uid: 'first' }],
      data: { first: { Info: { ScriptId: 'missing' } } },
    })
    const snapshot = await fetchTaskTargetSnapshot()
    await expect(fetchTaskScope(snapshot.targets[0], snapshot.targets)).rejects.toThrow(
      'core.scheduler.scope.targetMissing'
    )
  })
})
