import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'

vi.mock('@/api', () => ({ MaaFwService: {}, OpenAPI: {} }))
vi.mock('@/api/core/request', () => ({ request: vi.fn() }))
vi.mock('@/composables/useScriptCapabilities', () => ({ fetchScriptCapabilities: vi.fn() }))

const { candidateDirs, findMfwProject, markChecked, shouldCheckOnOpen } =
  await import('./useMfwProjectHint')

const store = new Map<string, string>()
beforeEach(() => {
  store.clear()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => store.set(key, value),
  })
})

describe('MFW 项目提示', () => {
  it('候选目录取根目录和主程序所在目录，不分大小写去重、跳过未设置', () => {
    expect(candidateDirs('D:\\Games\\MaaEnd\\', 'd:\\games\\maaend\\MaaEnd.exe')).toEqual([
      'D:\\Games\\MaaEnd',
    ])
    expect(candidateDirs('.', 'D:\\a\\b\\run.exe')).toEqual(['D:\\a\\b'])
    expect(candidateDirs('', '.')).toEqual([])
  })

  it('打开页面每个脚本只查一次；当时没有 MFW、后来装上了再查一次', () => {
    expect(shouldCheckOnOpen('s1', false)).toBe(true)
    markChecked('s1', false)
    expect(shouldCheckOnOpen('s1', false)).toBe(false)
    expect(shouldCheckOnOpen('s1', true)).toBe(true)
    markChecked('s1', true)
    expect(shouldCheckOnOpen('s1', true)).toBe(false)
    expect(shouldCheckOnOpen('s1', false)).toBe(false)
    expect(shouldCheckOnOpen('s2', true)).toBe(true)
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
    expect(await findMfwProject(['D:\\bad', 'D:\\p'], true, { fileExists, detect })).toEqual({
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
