import { beforeEach, expect, it, vi } from 'vite-plus/test'
import {
  clearPluginDownloadTasks,
  removePluginDownloadTask,
  upsertPluginDownloadTask,
  usePluginDownloadCenter,
} from './pluginDownloadCenter'
import type { PluginDownloadTask } from './pluginDownloadCenter'

const base = (
  overrides: Partial<PluginDownloadTask> = {}
): Omit<PluginDownloadTask, 'startedAt' | 'updatedAt'> => ({
  uid: 'a',
  pluginId: 'plugin-a',
  name: '示例插件',
  icon: { kind: 'initial', text: '示', tone: 'primary' },
  upgrade: true,
  version: '2.0.0',
  installedVersion: '1.0.0',
  phase: 'running',
  detail: '正在下载插件包',
  progressPercent: 42,
  cancelling: false,
  batch: false,
  cancel: vi.fn(async () => true),
  ...overrides,
})

beforeEach(() => clearPluginDownloadTasks())

it('全局下载中心镜像真实步骤与百分比，并在任务结束后自动移除', () => {
  const center = usePluginDownloadCenter()
  upsertPluginDownloadTask(base())
  expect(center.activeCount.value).toBe(1)
  expect(center.activeTasks.value[0]).toMatchObject({
    uid: 'a',
    detail: '正在下载插件包',
    progressPercent: 42,
    phase: 'running',
  })
  const startedAt = center.activeTasks.value[0].startedAt
  upsertPluginDownloadTask({
    ...base(),
    detail: '正在安装',
    progressPercent: 88,
  })
  expect(center.activeTasks.value[0]).toMatchObject({
    detail: '正在安装',
    progressPercent: 88,
    startedAt,
  })
  upsertPluginDownloadTask(base({ phase: 'succeeded' }))
  expect(center.activeCount.value).toBe(0)
})

it('取消队列项后移除，取消回调原样保留', async () => {
  const center = usePluginDownloadCenter()
  const cancel = vi.fn(async () => true)
  upsertPluginDownloadTask(base({ uid: 'b', phase: 'queued', detail: null, cancel }))
  expect(center.activeTasks.value[0]?.cancel).toBe(cancel)
  removePluginDownloadTask('b')
  expect(center.activeCount.value).toBe(0)
})
