import { renderToString } from '@vue/server-renderer'
import { createSSRApp, type VNode } from 'vue'
import { expect, it, vi } from 'vite-plus/test'
import {
  WS_DESKTOP_SESSION_LOGIN_FINISHED,
  WS_DESKTOP_SESSION_LOGIN_NEEDED,
  WS_ID_MAIN,
  WS_PLUGIN_MESSAGE,
} from './websocket/types'

interface Notice {
  message: string
  description: () => VNode
  duration: number | null
}

const { prompt, send, translate, success, error } = vi.hoisted(() => ({
  prompt: vi.fn<() => Promise<boolean>>(),
  send: vi.fn(),
  translate: vi.fn<(key: string) => string>(key => key),
  success: vi.fn<(notice: Notice) => void>(),
  error: vi.fn<(notice: Notice) => void>(),
}))
vi.mock('@/composables/useDesktopSessionLogin', () => ({ promptScheduledDesktopLogin: prompt }))
vi.mock('./websocket/connection', () => ({ send }))
vi.mock('@/i18n', () => ({ translate }))
vi.mock('ant-design-vue', () => ({ notification: { success, error } }))

it('断线时取消登录，重投只回送取消结果，下次独立触发仍可登录', async () => {
  vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ warn: vi.fn() }) } })
  const { bootstrapSystemNotices, disposeSystemNotices } = await import('./systemNotices')
  const { dispatchMessage } = await import('./websocket/subscriptions')
  const deliver = (requestId: string) =>
    dispatchMessage({ id: WS_ID_MAIN, type: WS_DESKTOP_SESSION_LOGIN_NEEDED, data: { requestId } })
  let cancel!: (retry: boolean) => void
  prompt
    .mockReturnValueOnce(
      new Promise<boolean>(resolve => {
        cancel = resolve
      })
    )
    .mockResolvedValue(true)
  bootstrapSystemNotices()
  try {
    deliver('first')
    await vi.waitFor(() => expect(prompt).toHaveBeenCalledTimes(1))
    send.mockReturnValueOnce(false)
    cancel(false)
    const cancelled = { requestId: 'first', retryStartup: false }
    await vi.waitFor(() =>
      expect(send).toHaveBeenCalledWith(WS_ID_MAIN, WS_DESKTOP_SESSION_LOGIN_FINISHED, cancelled)
    )

    send.mockReturnValue(true)
    deliver('first')
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2))
    expect(send).toHaveBeenLastCalledWith(WS_ID_MAIN, WS_DESKTOP_SESSION_LOGIN_FINISHED, cancelled)
    expect(prompt).toHaveBeenCalledTimes(1)

    deliver('next')
    await vi.waitFor(() =>
      expect(send).toHaveBeenLastCalledWith(WS_ID_MAIN, WS_DESKTOP_SESSION_LOGIN_FINISHED, {
        requestId: 'next',
        retryStartup: true,
      })
    )
    expect(prompt).toHaveBeenCalledTimes(2)
  } finally {
    disposeSystemNotices()
    vi.unstubAllGlobals()
  }
})

async function setupPluginNotices() {
  vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ warn: vi.fn() }) } })
  const { bootstrapSystemNotices, disposeSystemNotices } = await import('./systemNotices')
  const { dispatchMessage } = await import('./websocket/subscriptions')
  success.mockClear()
  error.mockClear()
  bootstrapSystemNotices()
  return {
    dispatch: (data: Parameters<typeof dispatchMessage>[0]['data']) =>
      dispatchMessage({
        id: 'Plugin',
        type: WS_PLUGIN_MESSAGE,
        data: { pluginId: 'demo', projectName: 'Demo project', ...data },
      }),
    dispose: () => {
      disposeSystemNotices()
      vi.unstubAllGlobals()
    },
  }
}

it('插件完成通知显示本地日期与正文，并按普通通知时长关闭', async () => {
  const { dispatch, dispose } = await setupPluginNotices()
  try {
    const date = '2026-12-02T14:30:00+00:00'
    translate.mockReturnValueOnce('完成')
    dispatch({ kind: 'completed', date, content: 'Finished <ok>' })

    expect(success).toHaveBeenCalledOnce()
    expect(error).not.toHaveBeenCalled()
    const [notice] = success.mock.calls[0]!
    expect(notice.message).toBe('[完成] Demo project')
    expect(notice.duration).toBe(4.5)
    const html = await renderToString(createSSRApp({ render: notice.description }))
    expect(html).toContain(new Date(date).toLocaleString())
    expect(html).toContain('Finished &lt;ok&gt;')
  } finally {
    dispose()
  }
})

it('带安全截图的多行完成通知保留到用户关闭', async () => {
  const { dispatch, dispose } = await setupPluginNotices()
  try {
    const dataUrl =
      'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZsAAAAASUVORK5CYII='
    dispatch({
      kind: 'completed',
      date: '2026-12-02T14:30:00+00:00',
      content: 'First line\nSecond line',
      image: { mimeType: 'image/png', dataUrl },
    })
    expect(success).toHaveBeenCalledOnce()
    const [notice] = success.mock.calls[0]!
    expect(notice.duration).toBeNull()
    const html = await renderToString(createSSRApp({ render: notice.description }))
    expect(html).toContain('First line\nSecond line')
    expect(html).toContain(`<img src="${dataUrl}" alt="Demo project"`)
  } finally {
    dispose()
  }
})

it.each([
  ['failed', 'Task failed', 'javascript:alert(1)'],
  ['error', 'Error', 'data:image/svg+xml;base64,PHN2Zy8+'],
])('插件 %s 通知保留错误正文并忽略不安全的图片', async (kind, label, dataUrl) => {
  const { dispatch, dispose } = await setupPluginNotices()
  try {
    dispatch({
      kind,
      date: 'unknown date',
      content: 'Failed to run',
      image: { mimeType: 'image/png', dataUrl },
    })
    expect(success).not.toHaveBeenCalled()
    expect(error).toHaveBeenCalledOnce()
    const [notice] = error.mock.calls[0]!
    expect(notice.message).toBe(`[${label}] Demo project`)
    expect(notice.duration).toBeNull()
    const html = await renderToString(createSSRApp({ render: notice.description }))
    expect(html).toContain('unknown date')
    expect(html).toContain('Failed to run')
    expect(html).not.toContain('<img')
  } finally {
    dispose()
  }
})
