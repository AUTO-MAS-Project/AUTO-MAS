import { afterEach, describe, expect, it } from 'vitest'
import {
  clearPluginDownloadTasks,
  removePluginDownloadTask,
  upsertPluginDownloadTask,
  usePluginDownloadCenter,
} from './pluginDownloadCenter'

const baseTask = {
  pluginId: 'demo',
  name: '演示插件',
  icon: { kind: 'generic' as const, tone: 'neutral' as const },
  upgrade: false,
  version: '1.0.0',
  installedVersion: null,
  detail: null,
  cancelling: false,
  batch: false,
}

describe('pluginDownloadCenter', () => {
  afterEach(() => clearPluginDownloadTasks())

  it('按开始时间排序展示进行中的任务，并保留首次开始时间', () => {
    upsertPluginDownloadTask({
      ...baseTask,
      uid: 'b',
      name: 'B',
      phase: 'queued',
      startedAt: 20,
    })
    upsertPluginDownloadTask({
      ...baseTask,
      uid: 'a',
      name: 'A',
      phase: 'running',
      startedAt: 10,
    })
    upsertPluginDownloadTask({
      ...baseTask,
      uid: 'a',
      name: 'A',
      phase: 'waiting',
      startedAt: 999,
    })
    const { activeTasks, activeCount } = usePluginDownloadCenter()
    expect(activeCount.value).toBe(2)
    expect(activeTasks.value.map(task => task.uid)).toEqual(['a', 'b'])
    expect(activeTasks.value[0]?.startedAt).toBe(10)
    expect(activeTasks.value[0]?.phase).toBe('waiting')
  })

  it('进入终态、主动移除或清空后不再出现在下载列表里', () => {
    upsertPluginDownloadTask({ ...baseTask, uid: 'a', phase: 'running', startedAt: 1 })
    upsertPluginDownloadTask({ ...baseTask, uid: 'b', phase: 'queued', startedAt: 2 })
    upsertPluginDownloadTask({ ...baseTask, uid: 'a', phase: 'succeeded', startedAt: 1 })
    const { activeTasks } = usePluginDownloadCenter()
    expect(activeTasks.value.map(task => task.uid)).toEqual(['b'])
    removePluginDownloadTask('b')
    expect(activeTasks.value).toEqual([])
    upsertPluginDownloadTask({ ...baseTask, uid: 'c', phase: 'running', startedAt: 3 })
    clearPluginDownloadTasks()
    expect(activeTasks.value).toEqual([])
  })
})
