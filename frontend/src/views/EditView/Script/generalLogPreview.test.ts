import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { readGeneralLogPreview } from './generalLogPreview'

const sample = 'D:/logs/game-2000-01-01.log'
const current = 'D:/logs/game-2026-01-03.log'
const format = 'game-%Y-%m-%d'
const readFile = vi.fn(async (path: string) => path)
const fileExists = vi.fn(async (_path: string) => false)
const resolveGeneralLogPreview = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  fileExists.mockResolvedValue(false)
  vi.stubGlobal('window', {
    electronAPI: { readFile, fileExists, resolveGeneralLogPreview },
  })
})

afterEach(() => vi.unstubAllGlobals())

describe('通用托管日志预览', () => {
  it('样例仍存在时读取所选日志，不扫描目录', async () => {
    fileExists.mockResolvedValue(true)
    expect(await readGeneralLogPreview('script', sample, format)).toBe(sample)
    expect(resolveGeneralLogPreview).not.toHaveBeenCalled()
    expect(readFile).toHaveBeenCalledExactlyOnceWith(sample)
  })

  it('固定路径不启动文件名格式解析', async () => {
    expect(await readGeneralLogPreview('script', sample, '')).toBe(sample)
    expect(fileExists).not.toHaveBeenCalled()
    expect(resolveGeneralLogPreview).not.toHaveBeenCalled()
    expect(readFile).toHaveBeenCalledExactlyOnceWith(sample)
  })

  it('日期轮换后用桌面专用 IPC 定位日志，再调用原文件读取 IPC', async () => {
    resolveGeneralLogPreview.mockResolvedValue(current)
    expect(await readGeneralLogPreview('script', sample, format)).toBe(current)
    expect(resolveGeneralLogPreview).toHaveBeenCalledExactlyOnceWith('script', sample, format)
    expect(readFile).toHaveBeenCalledExactlyOnceWith(current)
  })

  it('没有匹配日志时显示具体错误而不是读取其它文件', async () => {
    const message = '日志目录中没有符合文件名格式的文件'
    resolveGeneralLogPreview.mockRejectedValue(new Error(message))
    await expect(readGeneralLogPreview('script', sample, format)).rejects.toThrow(message)
    expect(readFile).not.toHaveBeenCalled()
  })

  it('未托管的外部后端没有现有桌面凭据时显示明确错误', async () => {
    const message = '日志预览定位仅限本机桌面宿主'
    resolveGeneralLogPreview.mockRejectedValue(new Error(message))
    await expect(readGeneralLogPreview('script', sample, format)).rejects.toThrow(message)
    expect(readFile).not.toHaveBeenCalled()
  })
})
