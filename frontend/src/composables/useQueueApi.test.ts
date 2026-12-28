import { Service } from '@/api'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { queueApi } from './useQueueApi'

vi.hoisted(() => {
  vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ error: vi.fn() }) } })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('把队列新顺序提交给后端并原样返回响应', async () => {
  const response = { code: 200, status: 'success', message: '' }
  const request = vi.spyOn(Service, 'reorderQueueApiQueueOrderPost').mockResolvedValue(response)

  await expect(queueApi.reorderQueues({ indexList: ['b', 'a'] })).resolves.toBe(response)
  expect(request).toHaveBeenCalledWith({ indexList: ['b', 'a'] })
})

it('队列重排请求抛错时向调用方传播', async () => {
  const error = new Error('network down')
  vi.spyOn(Service, 'reorderQueueApiQueueOrderPost').mockRejectedValue(error)

  await expect(queueApi.reorderQueues({ indexList: ['b', 'a'] })).rejects.toBe(error)
})
