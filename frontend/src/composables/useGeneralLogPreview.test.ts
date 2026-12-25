import { expect, it, vi } from 'vite-plus/test'
import { scriptDesktop } from '@/host/scriptTools'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

const read = vi.hoisted(() => vi.fn())
vi.mock('@/api', () => ({
  OpenAPI: { BASE: 'http://localhost' },
  LogPreviewIn: { mode: { HEAD: 'head', TAIL: 'tail' } },
  Service: { previewGeneralLogApiScriptsGeneralLogPreviewPost: read },
}))
vi.mock('@/composables/useShareAuthorization', () => ({}))
vi.mock('@/router/scriptEditorRoutes', () => ({}))
vi.mock('@/utils/environment', () => ({ isRemoteWeb: false }))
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
