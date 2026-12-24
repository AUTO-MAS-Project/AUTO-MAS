import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { request } from '@/api/core/request'
import { readGeneralLogPreview } from './generalLogPreview'

vi.mock('@/api/core/request', () => ({ request: vi.fn() }))

const sample = 'D:/logs/game-2000-01-01.log'
const current = 'D:/logs/game-2026-01-03.log'
const format = 'game-%Y-%m-%d'
const readFile = vi.fn(async (path: string) => path)
const fileExists = vi.fn(async (_path: string) => false)

beforeEach(() => {
  vi.clearAllMocks()
  fileExists.mockResolvedValue(false)
  vi.stubGlobal('window', { electronAPI: { readFile, fileExists } })
})

afterEach(() => vi.unstubAllGlobals())

describe('通用托管日志预览', () => {
  it('样例仍存在时读取所选日志，不扫描目录', async () => {
    fileExists.mockResolvedValue(true)
    expect(await readGeneralLogPreview('script', sample, format)).toBe(sample)
    expect(request).not.toHaveBeenCalled()
    expect(readFile).toHaveBeenCalledExactlyOnceWith(sample)
  })

  it('固定路径不启动文件名格式解析', async () => {
    expect(await readGeneralLogPreview('script', sample, '')).toBe(sample)
    expect(fileExists).not.toHaveBeenCalled()
    expect(request).not.toHaveBeenCalled()
    expect(readFile).toHaveBeenCalledExactlyOnceWith(sample)
  })

  it('日期轮换后用已保存的格式定位日志，再调用原文件读取 IPC', async () => {
    vi.mocked(request).mockResolvedValue({ code: 200, path: current })
    expect(await readGeneralLogPreview('script', sample, format)).toBe(current)
    expect(request).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        method: 'POST',
        url: '/api/scripts/general-log-preview',
        body: { scriptId: 'script', logPath: sample, logPathFormat: format },
      })
    )
    expect(readFile).toHaveBeenCalledExactlyOnceWith(current)
  })

  it('没有匹配日志时显示具体错误而不是读取其它文件', async () => {
    const message = '日志目录中没有符合文件名格式的文件'
    vi.mocked(request).mockResolvedValue({ code: 404, path: null, message })
    await expect(readGeneralLogPreview('script', sample, format)).rejects.toThrow(message)
    expect(readFile).not.toHaveBeenCalled()
  })
})
