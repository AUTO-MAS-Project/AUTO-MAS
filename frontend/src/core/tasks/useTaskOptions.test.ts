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
vi.mock('@/core/i18n', () => ({ translate: (key: string) => key }))
import { queryClient } from '@/core/services/queryClient'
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

  it('声明式插件按 info.name / info.enabled 读取托管与账号', async () => {
    api.queues.mockResolvedValue({ code: 200, index: [], data: {} })
    api.scripts.mockResolvedValue({
      code: 200,
      index: [{ uid: 'sra' }],
      data: { sra: { info: { name: 'SRA 托管' }, Instance: { RunMode: 'cli' } } },
    })
    api.users.mockResolvedValue({
      code: 200,
      index: [{ uid: 'first' }, { uid: 'second' }],
      data: {
        first: {
          info: { name: '账号一', enabled: false },
          Info: { Name: '私有分组', Status: true },
        },
        second: { info: { name: '', enabled: true } },
      },
    })
    const snapshot = await fetchTaskTargetSnapshot()
    expect(snapshot.targets).toEqual([
      {
        value: 'sra',
        name: 'SRA 托管',
        label: 'core.scheduler.scope.script · SRA 托管',
        kind: 'script',
      },
    ])
    const scope = await fetchTaskScope(snapshot.targets[0], snapshot.targets)
    expect(scope.entries).toHaveLength(1)
    expect(scope.entries[0].users).toEqual([
      { uid: 'first', name: '账号一', enabled: false },
      { uid: 'second', name: 'second', enabled: true },
    ])
  })
})
