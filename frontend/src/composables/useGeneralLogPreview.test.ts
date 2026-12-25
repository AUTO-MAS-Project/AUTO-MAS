import { expect, it, vi } from 'vite-plus/test'
import { scriptDesktop } from '@/host/scriptTools'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

const read = vi.hoisted(() => vi.fn())
vi.mock('@/api', () => ({
  OpenAPI: { BASE: 'http://localhost' },
  LogPreviewIn: { mode: { HEAD: 'head', TAIL: 'tail' } },
  Service: { previewGeneralLogApiScriptsGeneralLogPreviewPost: read },
}))

vi.mock('@/router/scriptEditorRoutes', () => ({}))
const environment = vi.hoisted(() => ({ isRemoteWeb: false }))
vi.mock('@/utils/environment', () => environment)
const panel = { target: { kind: 'script', scriptId: 'script' } } as PluginPanelContext

it('打包页面按脚本获取本机短期预览凭据', async () => {
  read.mockReset().mockResolvedValue({ code: 200 })
  const authorizeLocalTool = vi.fn().mockResolvedValue('proof')
  vi.stubGlobal('window', { electronAPI: { authorizeLocalTool } })
  vi.stubGlobal('location', { protocol: 'file:' })
  try {
    await scriptDesktop(panel).previewLog('head', 100, '')
    expect(authorizeLocalTool).toHaveBeenCalledWith(
      'http://localhost',
      'general',
      'script',
      'log-preview'
    )
    expect(read).toHaveBeenCalledWith(expect.objectContaining({ scriptId: 'script' }), 'proof')
  } finally {
    vi.unstubAllGlobals()
  }
})

it('账号面板不能申请托管日志凭据', () => {
  expect(() =>
    scriptDesktop({ target: { kind: 'user', scriptId: 'script' } } as PluginPanelContext)
  ).toThrow('script_panel_required')
})

it('远程网页不读取本机目录、文件或预览凭据', async () => {
  const native = {
    authorizeLocalTool: vi.fn(),
    getAppPath: vi.fn(),
    checkGeneralLocalLogFile: vi.fn(),
  }
  vi.stubGlobal('window', { electronAPI: native })
  vi.stubGlobal('location', { protocol: 'file:' })
  read.mockReset()
  environment.isRemoteWeb = true
  try {
    const desktop = scriptDesktop(panel)
    expect(desktop.remote).toBe(true)
    expect(await desktop.appData()).toBe('')
    expect(await desktop.checkLocalFile('local.log')).toBeNull()
    await expect(desktop.previewLog('head', 1)).rejects.toThrow('local_tool_unavailable')
    for (const method of Object.values(native)) expect(method).not.toHaveBeenCalled()
    expect(read).not.toHaveBeenCalled()
  } finally {
    environment.isRemoteWeb = false
    vi.unstubAllGlobals()
  }
})

it('本机 HTTP 不签发桌面凭据，未指定日志格式时请求体省略该字段', async () => {
  const authorizeLocalTool = vi.fn()
  vi.stubGlobal('window', { electronAPI: { authorizeLocalTool } })
  vi.stubGlobal('location', { protocol: 'http:' })
  read.mockReset().mockResolvedValue({ code: 200 })
  try {
    await scriptDesktop(panel).previewLog('tail', 5)
    const [body, proof] = read.mock.calls[0]
    expect(JSON.parse(JSON.stringify(body))).toEqual({ scriptId: 'script', mode: 'tail', lines: 5 })
    expect(proof).toBeUndefined()
    expect(authorizeLocalTool).not.toHaveBeenCalled()
  } finally {
    vi.unstubAllGlobals()
  }
})
