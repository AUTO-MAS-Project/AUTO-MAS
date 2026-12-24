import type { BrowserWindow, IpcMainInvokeEvent } from 'electron'
import { createServer } from 'node:http'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { registerGeneralLogPreviewHandlers } from './generalLogPreviewHandlers'

const mocks = vi.hoisted(() => ({ handle: vi.fn(), development: '' }))
vi.mock('electron', () => ({
  app: { getAppPath: () => resolve('test-app') },
  ipcMain: { handle: mocks.handle },
}))
vi.mock('../services/analyticsService', () => ({
  analyticsService: {},
  refreshAnalyticsPreference: vi.fn(),
}))
vi.mock('../services/instanceConfig', () => ({ getDevelopmentServerUrl: () => mocks.development }))
vi.mock('../services/desktopSessionControl', () => ({
  desktopSessionControlToken: 'fixture-control-token',
}))

beforeEach(() => {
  vi.clearAllMocks()
  mocks.development = ''
})
afterEach(() => {
  mocks.development = ''
})

describe('通用托管日志预览桌面 IPC', () => {
  it.each(['packaged', 'development', 'external'] as const)(
    '%s 仅把已配置参数经主进程送到本机查询',
    async mode => {
      const sample = 'D:/logs/game-2000-01-01.log'
      const target = 'D:/logs/game-2026-01-03.log'
      const requests: unknown[] = []
      const server = createServer(async (request, response) => {
        const chunks: Buffer[] = []
        for await (const chunk of request) chunks.push(chunk)
        requests.push({
          method: request.method,
          url: request.url,
          authenticated: request.headers['x-mas-desktop-session'] === 'fixture-control-token',
          body: JSON.parse(Buffer.concat(chunks).toString('utf-8')),
        })
        response.setHeader('Content-Type', 'application/json')
        if (mode === 'external') {
          response.statusCode = 403
          return response.end(JSON.stringify({ detail: '日志预览定位仅限本机桌面宿主' }))
        }
        return response.end(JSON.stringify({ code: 200, path: target }))
      })
      await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
      try {
        const address = server.address()
        if (!address || typeof address === 'string') throw new Error('测试服务器未监听')
        if (mode === 'development') mocks.development = 'http://127.0.0.1:5173/'
        const mainFrame = {
          url:
            mocks.development || pathToFileURL(join(resolve('test-app'), 'dist/index.html')).href,
        }
        const webContents = { mainFrame }
        const window = { isDestroyed: () => false, webContents } as unknown as BrowserWindow
        registerGeneralLogPreviewHandlers(
          () => window,
          () => `http://127.0.0.1:${address.port}`
        )
        const handler = mocks.handle.mock.lastCall![1] as (
          event: IpcMainInvokeEvent,
          scriptId: string,
          logPath: string,
          logPathFormat: string
        ) => Promise<string>
        const event = {
          sender: webContents,
          senderFrame: mainFrame,
        } as unknown as IpcMainInvokeEvent
        const result = handler(event, 'script', sample, 'game-%Y-%m-%d')
        if (mode === 'external') {
          await expect(result).rejects.toThrow('日志预览定位仅限本机桌面宿主')
        } else {
          await expect(result).resolves.toBe(target)
        }
        expect(requests).toEqual([
          {
            method: 'POST',
            url: '/api/scripts/general-log-preview',
            authenticated: true,
            body: { scriptId: 'script', logPath: sample, logPathFormat: 'game-%Y-%m-%d' },
          },
        ])
      } finally {
        server.close()
      }
    }
  )
})
