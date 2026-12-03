import { describe, expect, it, vi } from 'vite-plus/test'
import { request } from '@/api/core/request'
import { useMaaFWEmbeddedApi } from './useMaaFWEmbeddedApi'

const { finish } = vi.hoisted(() => ({ finish: vi.fn() }))
vi.mock('@/api/core/request', () => ({ request: vi.fn() }))
vi.mock('@/utils/analytics', () => ({
  getAnalyticsScriptType: () => 'MaaFW',
  beginAnalyticsOperation: () => ({ finish }),
}))

describe('脚本创建的项目复用', () => {
  it('项目更新插件未提供候选服务时显示空列表', async () => {
    vi.mocked(request).mockResolvedValueOnce({ code: 200, data: [] })

    await expect(useMaaFWEmbeddedApi().listEmbeddedSources()).resolves.toEqual([])
    expect(request).toHaveBeenLastCalledWith(
      expect.anything(),
      expect.objectContaining({
        method: 'POST',
        url: '/api/scripts/creation/project-sources',
        body: {},
      })
    )
  })

  it('项目更新插件未提供复用服务时显示安装启用提示，并记录失败', async () => {
    const message = '请安装并启用支持此操作的 MFW 项目更新插件'
    vi.mocked(request).mockResolvedValueOnce({ code: 503, message })

    await expect(useMaaFWEmbeddedApi().cloneEmbedded('target', 'source')).rejects.toThrow(message)
    expect(request).toHaveBeenLastCalledWith(
      expect.anything(),
      expect.objectContaining({
        method: 'POST',
        url: '/api/scripts/creation/reuse-project',
        body: { scriptId: 'target', sourceScriptId: 'source' },
      })
    )
    expect(finish).toHaveBeenCalledExactlyOnceWith({
      script_type: 'MaaFW',
      operation_kind: 'import',
      engine_kind: 'embedded',
      outcome: 'failure',
    })
  })
})
