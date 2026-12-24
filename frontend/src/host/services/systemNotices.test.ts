import { renderToString } from '@vue/server-renderer'
import { createSSRApp, type VNode } from 'vue'
import { expect, it, vi } from 'vite-plus/test'
import {
  WS_EXECUTION_SESSION_PREVIEW,
  WS_EXECUTION_SESSION_PROMPT,
  WS_PLUGIN_MESSAGE,
} from '../websocket/types'

interface Notice {
  message: string
  description: () => VNode
  duration: number | null
}

const { translate, success, error } = vi.hoisted(() => ({
  translate: vi.fn<(key: string) => string>(key => key),
  success: vi.fn<(notice: Notice) => void>(),
  error: vi.fn<(notice: Notice) => void>(),
}))
vi.mock('@/host/i18n', () => ({ translate }))
vi.mock('ant-design-vue', () => ({ notification: { success, error } }))

it('重连重投复用同一会话提示，宿主结束等待时清除', async () => {
  const { dispose } = await setupPluginNotices()
  const { sessionPrompt } = await import('./systemNotices')
  const { dispatchMessage } = await import('../websocket/subscriptions')
  const route = { id: 'child_session', type: WS_EXECUTION_SESSION_PROMPT }
  const data = {
    id: 'same',
    state: 'waiting_auth',
    expiresAt: Date.now() + 120000,
    reason: 'password_required',
  }
  try {
    dispatchMessage({ ...route, data })
    dispatchMessage({ ...route, data })
    await vi.waitFor(() => expect(sessionPrompt.value).toEqual(data))
    dispatchMessage({ ...route, data: { state: 'idle' } })
    await vi.waitFor(() => expect(sessionPrompt.value).toBeUndefined())
  } finally {
    dispose()
  }
})

it('执行会话预览通知按会话类型与静默模式转发到 Electron', async () => {
  const desktopSessionAttachForTask = vi.fn()
  const localRdpOpenForTask = vi.fn()
  vi.stubGlobal('window', {
    electronAPI: {
      getLogger: () => ({ warn: vi.fn() }),
      desktopSessionAttachForTask,
      localRdpOpenForTask,
    },
  })
  const { bootstrapSystemNotices, disposeSystemNotices } = await import('./systemNotices')
  const { dispatchMessage } = await import('../websocket/subscriptions')
  bootstrapSystemNotices()
  try {
    dispatchMessage({
      id: 'child_session',
      type: WS_EXECUTION_SESSION_PREVIEW,
      data: { target: 'child_session', kind: 'child_session', silent: true },
    })
    dispatchMessage({
      id: 'local_user',
      type: WS_EXECUTION_SESSION_PREVIEW,
      data: { target: 'local_user:u3', kind: 'local_user', channelId: 'u3', silent: false },
    })
    expect(desktopSessionAttachForTask).toHaveBeenCalledWith({ silent: true })
    expect(localRdpOpenForTask).toHaveBeenCalledWith('u3', { silent: false })
  } finally {
    disposeSystemNotices()
    vi.unstubAllGlobals()
  }
})

async function setupPluginNotices() {
  vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ warn: vi.fn() }) } })
  const { bootstrapSystemNotices, disposeSystemNotices } = await import('./systemNotices')
  const { dispatchMessage } = await import('../websocket/subscriptions')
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
