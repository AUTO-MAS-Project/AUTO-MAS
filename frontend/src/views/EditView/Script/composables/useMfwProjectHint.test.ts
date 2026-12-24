import { describe, expect, it, vi } from 'vite-plus/test'
import { request } from '@/api/core/request'

vi.mock('@/api/core/request', () => ({ request: vi.fn() }))
vi.mock('@/shared/composables/useScriptCapabilities', () => ({ fetchScriptCapabilities: vi.fn() }))

const { findMfwProject, importIntoMfw } = await import('./useMfwProjectHint')

describe('MFW 项目提示', () => {
  it('只认目录本身的 interface.json / jsonc；没装 MFW 只提醒、插件说不能导入就不提示', async () => {
    const files = new Set(['D:\\p\\interface.jsonc', 'D:\\bad\\interface.json'])
    const fileExists = async (path: string) => files.has(path)
    const detect = vi.fn(async (path: string) =>
      path === 'D:\\bad'
        ? { loadable: false, error: 'V1' }
        : { loadable: true, name: 'Demo', version: 'v1' }
    )

    expect(await findMfwProject(['D:\\none'], true, { fileExists, detect })).toBeNull()
    expect(await findMfwProject(['D:\\p'], false, { fileExists, detect })).toEqual({
      projectPath: 'D:\\p',
      canConvert: false,
    })
    expect(detect).not.toHaveBeenCalled()
    expect(await findMfwProject(['D:\\bad'], true, { fileExists, detect })).toBeNull()
    expect(await findMfwProject(['D:\\p'], true, { fileExists, detect })).toEqual({
      projectPath: 'D:\\p',
      canConvert: true,
      name: 'Demo',
      version: 'v1',
    })
  })

  it('插件没有检查接口或检查出错时按文件存在提示转换', async () => {
    const fileExists = async () => true
    expect(await findMfwProject(['D:\\p'], true, { fileExists, detect: async () => null })).toEqual(
      { projectPath: 'D:\\p', canConvert: true }
    )
    expect(
      await findMfwProject(['D:\\p'], true, {
        fileExists,
        detect: async () => {
          throw new Error('boom')
        },
      })
    ).toEqual({ projectPath: 'D:\\p', canConvert: true })
  })

  it('项目更新插件未提供导入服务时显示安装启用提示', async () => {
    const message = '请安装并启用支持此操作的 MFW 项目更新插件'
    const sourcePath = 'D:\\p'
    vi.mocked(request).mockResolvedValueOnce({ code: 503, message })

    await expect(importIntoMfw('target', sourcePath)).rejects.toThrow(message)
    expect(request).toHaveBeenLastCalledWith(
      expect.anything(),
      expect.objectContaining({
        method: 'POST',
        url: '/api/scripts/project-hint/import',
        body: { scriptId: 'target', sourcePath },
      })
    )
  })
})
