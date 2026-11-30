import { describe, expect, it, vi } from 'vite-plus/test'

vi.mock('@/api', () => ({ MaaFwService: {}, OpenAPI: {} }))
vi.mock('@/api/core/request', () => ({ request: vi.fn() }))
vi.mock('@/composables/useScriptCapabilities', () => ({ fetchScriptCapabilities: vi.fn() }))

const { findMfwProject, rootDir } = await import('./useMfwProjectHint')

describe('MFW 项目提示', () => {
  it('只看根目录，未设置（空或「.」）时不查', () => {
    expect(rootDir('D:\\Games\\MaaEnd\\')).toBe('D:\\Games\\MaaEnd')
    expect(rootDir('D:/Games/MaaEnd')).toBe('D:/Games/MaaEnd')
    expect(rootDir('.')).toBeNull()
    expect(rootDir('')).toBeNull()
  })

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
})
