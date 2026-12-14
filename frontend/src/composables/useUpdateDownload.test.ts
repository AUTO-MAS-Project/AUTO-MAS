import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import type { AppUpdateEvent } from '../../electron/services/appUpdateTypes'

const boundary = vi.hoisted(() => ({
  start: vi.fn(),
  install: vi.fn(),
  switchToCnb: vi.fn(),
  cancel: vi.fn(),
  cancelPreview: vi.fn(async () => {}),
  recalculate: vi.fn(),
  confirm: vi.fn(),
  stopTasks: vi.fn(),
  finishDownload: vi.fn(),
  started: vi.fn(),
  finishSwitch: vi.fn(),
  installChoice: vi.fn(),
  prompt: vi.fn().mockResolvedValue(true),
}))
vi.mock('@/composables/useConfirm', () => ({ openConfirm: boundary.prompt }))
vi.mock('@/services/updateDownloadApi', () => ({ updateDownloadApi: boundary }))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/services/websocket/connection', () => ({
  connectionState: () => ({ value: 'closed' }),
  onConnected: vi.fn(),
}))
vi.mock('@/utils/analytics', () => ({
  beginAnalyticsOperation: (event: string) => ({
    finish: event === 'update_install_requested' ? boundary.installChoice : boundary.finishSwitch,
  }),
}))
vi.mock('@/utils/updateAnalytics', () => ({
  analyticsUpdateSource: (source: string) => source,
  beginDownloadAnalytics: () => ({ started: boundary.started, finish: boundary.finishDownload }),
}))
vi.mock('ant-design-vue', () => ({
  Modal: { confirm: vi.fn() },
  message: { error: vi.fn(), success: vi.fn() },
}))

let flow: ReturnType<typeof import('./useUpdateDownload').useUpdateDownload>
let receive: (event: AppUpdateEvent) => void
const snapshot = (status: AppUpdateEvent['snapshot']['status'], source = 'GitHub') => ({
  status,
  source,
  version: 'v5.9.0',
  downloaded_size: 0,
  file_size: 100,
  speed: 0,
  file: null,
  message: null,
})

beforeEach(async () => {
  // 只隔离桌面事件、IPC 和统计传输，保留真实窗口状态及操作代次处理。
  vi.clearAllMocks()
  vi.stubGlobal('window', {
    electronAPI: {
      getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn() }),
      onAppUpdate: (listener: typeof receive) => {
        receive = listener
        return () => {}
      },
    },
  })
  flow = (await import('./useUpdateDownload')).useUpdateDownload()
  boundary.start.mockResolvedValue({ code: 200 })
})
afterEach(() => {
  // 释放模块持有的订阅、计时器和界面状态，避免后续场景接收到旧事件。
  flow.disposeUpdateDownloadSubscriptions()
  flow.reset()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function pendingSwitch() {
  let resolve!: (result: { code: number }) => void
  let reject!: (error: unknown) => void
  boundary.switchToCnb.mockReturnValueOnce(
    new Promise<{ code: number }>((done, fail) => {
      resolve = done
      reject = fail
    })
  )
  return { resolve, reject }
}

for (const mode of ['普通下载', '整包准备']) {
  const full = mode === '整包准备'
  const sendProgress = (state: 'downloading' | 'switchingSource', source = 'GitHub') => {
    if (full) sendPreparation({ download: state }, source)
    else receive({ type: 'progress', snapshot: snapshot(state, source) })
  }
  it.each(['completed', 'failed', 'cancelled'] as const)(
    mode + '换源只结束一次下载统计（%s）',
    async terminal => {
      const { resolve, reject } = pendingSwitch()
      await flow.start('v5.9.0', {})
      sendProgress('downloading')
      const switching = flow.switchToCnb()
      sendProgress('switchingSource')
      expect(full ? flow.preparation.value?.download : flow.status.value).toBe('switchingSource')
      expect(flow.modalVisible.value).toBe(true)
      expect(boundary.finishDownload).not.toHaveBeenCalled()
      if (terminal === 'completed') {
        sendProgress('downloading', 'CNB')
        if (full) {
          sendPreparation({ download: 'verified' }, 'CNB')
          sendPreparation({ download: 'verified' }, 'CNB')
        } else receive({ type: terminal, snapshot: snapshot(terminal, 'CNB') })
        resolve({ code: 200 })
      } else if (terminal === 'cancelled') {
        boundary.cancel.mockImplementationOnce(cancelWithEvent)
        await flow.cancel()
        reject(new DOMException('cancelled', 'AbortError'))
      } else {
        flow.background()
        receive({
          type: full ? 'preview' : 'failed',
          snapshot: { ...snapshot('failed', 'CNB'), message: 'download failed' },
        })
        reject(new Error('switch failed'))
      }
      await switching
      expect(boundary.started).toHaveBeenCalledExactlyOnceWith('GitHub')
      const cancelled = terminal === 'cancelled'
      const endStatus = full && terminal === 'completed' ? 'confirmed' : terminal
      expect(flow.status.value).toBe(cancelled ? 'idle' : endStatus)
      expect(flow.modalVisible.value).toBe(!cancelled)
      expect(boundary.finishDownload).toHaveBeenCalledExactlyOnceWith(
        cancelled ? 'GitHub' : 'CNB',
        terminal
      )
      if (terminal === 'failed') expect(flow.failureReason.value).toBe('download failed')
    }
  )
}

it('关闭失败窗口取消同一次升级重算，丢弃晚到的结果', async () => {
  const operationId = 'update-preview'
  const report = {
    outcome: 'query_incomplete' as const,
    stage: 'candidate.solve',
    message: '查询未完成',
    retryable: true,
    conflicts: [],
  }
  const failed = {
    ...snapshot('failed'),
    conflictReport: report,
    conflictPreview: { operationId, choices: [], report },
  }
  await flow.start('v5.9.0', {})
  receive({ type: 'failed', snapshot: failed })
  let finish!: (value: typeof failed) => void
  const result = new Promise<typeof failed>(resolve => {
    finish = resolve
  })
  boundary.recalculate.mockReturnValueOnce(result)
  const recalculating = flow.previewUninstalls()
  expect(flow.previewBusy.value).toBe(true)
  flow.reset()
  expect(boundary.cancelPreview).toHaveBeenCalledExactlyOnceWith(operationId)
  finish(failed)
  await recalculating
  expect(flow.previewBusy.value).toBe(false)
  expect(flow.modalVisible.value).toBe(false)
  expect(flow.conflictReport.value).toBeUndefined()
})

it('更新预检报告经 IPC 进入失败窗口，新下载清除旧报告', async () => {
  const conflictReport = {
    outcome: 'unsolvable',
    stage: 'preparing',
    retryable: false,
    message: '插件与目标版本冲突',
    conflicts: [
      { packageName: 'example-plugin', requirements: ['example-plugin>=2'], dependents: [] },
    ],
  } as const
  await flow.start('v5.9.0', {})
  receive({
    type: 'failed',
    snapshot: {
      ...snapshot('failed'),
      conflictReport: { ...conflictReport, conflicts: [...conflictReport.conflicts] },
    },
  })
  expect(flow.modalVisible.value).toBe(true)
  expect(flow.conflictReport.value).toEqual(conflictReport)
  await flow.start('v5.9.1', {})
  expect(flow.conflictReport.value).toBeUndefined()
})

it('普通升级换源期间取消不会被迟到的回执覆盖', async () => {
  const { resolve } = pendingSwitch()
  boundary.cancel.mockResolvedValueOnce({ code: 200 })
  await flow.start('v5.9.0', {})
  receive({ type: 'progress', snapshot: snapshot('downloading') })
  const switching = flow.switchToCnb()
  expect(flow.status.value).toBe('switchingSource')
  await flow.cancel()
  resolve({ code: 200 })
  await switching
  expect(flow.status.value).toBe('idle')
  expect(boundary.finishDownload).toHaveBeenCalledExactlyOnceWith('GitHub', 'cancelled')
})

it('普通升级下载完成后保留稍后安装和立即安装，确认安装前不自动启动', async () => {
  await flow.start('v5.9.0', {})
  receive({ type: 'progress', snapshot: snapshot('downloading') })
  flow.background()
  receive({ type: 'completed', snapshot: snapshot('completed') })
  expect(flow.modalVisible.value).toBe(false)
  expect(flow.status.value).toBe('completed')
  flow.open()
  flow.installLater()
  expect(boundary.install).not.toHaveBeenCalled()
  flow.open()
  boundary.install.mockResolvedValueOnce({ code: 200 })
  await flow.install()
  expect(boundary.install).toHaveBeenCalledOnce()
  expect(flow.status.value).toBe('idle')
})

const review = {
  operationId: 'one',
  revision: 'r1',
  originAppVersion: 'v5.8.0',
  appVersion: 'v5.9.0',
  sdkVersion: '5.9.0',
  pythonVersion: '3.12.13',
  changes: [],
  tasks: {
    instanceId: 'backend',
    creatingCount: 0,
    runningCount: 1,
    finishingCount: 0,
    activeTriggerCount: 0,
    activeCommunitySignCount: 0,
  },
}
const preparing = {
  ...snapshot('confirmed'),
  review: { ...review, policy: 'wait' as const },
  preparation: {
    phase: 'preparing' as const,
    download: 'downloading' as const,
    drained: false,
    stopping: false,
    environmentReady: false,
  },
}
function sendPreparation(
  patch: Partial<NonNullable<AppUpdateEvent['snapshot']['preparation']>>,
  source = 'GitHub',
  speed = 0
) {
  receive({
    type: 'preview',
    snapshot: { ...preparing, source, speed, preparation: { ...preparing.preparation, ...patch } },
  })
}

async function cancelWithEvent() {
  receive({ type: 'cancelled', snapshot: snapshot('cancelled') })
  return { code: 200 }
}

it('仅在真实 GitHub 下载持续低速时提示一次，过期的弹框不能切换下一次下载', async () => {
  vi.useFakeTimers()
  await flow.start('v5.9.0', {})
  sendPreparation({ download: 'downloading' }, 'GitHub', 1024)
  vi.advanceTimersByTime(10_000)
  sendPreparation({ download: 'downloading' }, 'GitHub', 1024)
  sendPreparation({ download: 'downloading' }, 'GitHub', 1024)
  expect(boundary.prompt).toHaveBeenCalledOnce()
  receive({
    type: 'preview',
    snapshot: { ...preparing, review: { ...preparing.review, operationId: 'new' } },
  })
  await boundary.prompt.mock.calls[0][0].onOk()
  expect(boundary.switchToCnb).not.toHaveBeenCalled()
})

it('预检事件晚于请求回执时先展示回执，不能误报开始下载', async () => {
  boundary.start.mockResolvedValueOnce({
    code: 200,
    snapshot: { ...snapshot('failed'), message: '当前版本尚未初始化' },
  })
  await flow.start('v5.9.0', {})
  expect(flow.status.value).toBe('failed')
  expect(flow.failureReason.value).toBe('当前版本尚未初始化')
  expect(boundary.started).not.toHaveBeenCalled()
})

it('预检只回传本轮标识和任务策略，确认期间拒绝二次点击且不记下载', async () => {
  boundary.start.mockImplementationOnce(async () => {
    receive({ type: 'preview', snapshot: { ...snapshot('awaiting_confirmation'), review } })
    return { code: 200 }
  })
  await flow.start('v5.9.0', {})
  expect(flow.status.value).toBe('awaiting_confirmation')
  boundary.confirm.mockResolvedValueOnce({
    ...snapshot('confirmed'),
    review: { ...review, policy: 'stop' },
  })
  await Promise.all([flow.confirmUpgrade('stop'), flow.confirmUpgrade('wait')])
  expect(boundary.confirm).toHaveBeenCalledExactlyOnceWith({
    operationId: 'one',
    revision: 'r1',
    policy: 'stop',
  })
  expect(flow.status.value).toBe('confirmed')
  expect(boundary.installChoice).toHaveBeenCalledExactlyOnceWith({
    choice: 'install_now',
    request_outcome: 'accepted',
  })
  expect(flow.previewBusy.value).toBe(false)
  expect(boundary.started).not.toHaveBeenCalled()
  expect(boundary.finishDownload).not.toHaveBeenCalled()
})

it('暂停接单期间显示等待回执，刷新界面也不能再次确认', async () => {
  await flow.start('v5.9.0', {})
  receive({
    type: 'preview',
    snapshot: {
      ...preparing,
      status: 'awaiting_confirmation',
      preparation: { ...preparing.preparation, phase: 'sealing', download: 'pending' },
    },
  })
  expect(flow.downloadHint.value).toBe('bootstrap.upgrade.pending')
  await flow.confirmUpgrade('stop')
  expect(boundary.confirm).not.toHaveBeenCalled()
})

it('并行准备期间隐藏弹窗不会被下载进度打断，可改为停止并取消整个升级', async () => {
  await flow.start('v5.9.0', {})
  sendPreparation({})
  flow.background()
  receive({ type: 'preview', snapshot: { ...preparing, downloaded_size: 50 } })
  expect(flow.modalVisible.value).toBe(false)
  expect(flow.progressPercent.value).toBe(50)
  flow.open()
  await flow.stopTasks()
  expect(boundary.stopTasks).toHaveBeenCalledWith(review.operationId)
  sendPreparation({ download: 'verified', stopping: true })
  await flow.stopTasks()
  expect(boundary.stopTasks).toHaveBeenCalledOnce()
  expect(boundary.finishDownload).toHaveBeenCalledExactlyOnceWith('GitHub', 'completed')
  flow.background()
  for (const phase of ['closing', 'launching'] as const) {
    sendPreparation({ phase, download: 'verified' })
    expect(flow.modalVisible.value).toBe(true)
    expect(flow.downloadHint.value).toContain(phase)
  }
  await flow.cancel()
  expect(boundary.cancel).not.toHaveBeenCalled()
  receive({ type: 'preview', snapshot: preparing })
  boundary.cancel.mockImplementationOnce(cancelWithEvent)
  await flow.cancel()
  expect(flow.status.value).toBe('idle')
  expect(flow.preparation.value).toBeUndefined()
})
