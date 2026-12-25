import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import type { AppUpdateEvent } from '../../../../electron/services/appUpdateTypes'

const boundary = vi.hoisted(() => ({
  start: vi.fn(),
  confirm: vi.fn(),
  status: vi.fn(),
  switchToCnb: vi.fn(),
  cancel: vi.fn(),
  cancelPreview: vi.fn(async () => {}),
  recalculate: vi.fn(),
  finishDownload: vi.fn(),
  started: vi.fn(),
  finishSwitch: vi.fn(),
}))
vi.mock('@/platform/update/updateDownloadApi', () => ({ updateDownloadApi: boundary }))
vi.mock('@/platform/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/platform/websocket/connection', () => ({
  connectionState: () => ({ value: 'closed' }),
  onConnected: vi.fn(),
}))
vi.mock('@/platform/telemetry/analytics', () => ({
  beginAnalyticsOperation: () => ({ finish: boundary.finishSwitch }),
}))
vi.mock('@/platform/telemetry/updateAnalytics', () => ({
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
  vi.unstubAllGlobals()
})

it.each(['completed', 'failed'] as const)(
  '换源保持窗口与整次下载观察，%s 事件只结束一次',
  async terminal => {
    // 换源进度不能被当成普通下载或终态，保存/预检失败也须在原窗口显示。
    let resolve!: (result: { code: number }) => void
    let reject!: (error: unknown) => void
    boundary.switchToCnb.mockReturnValue(
      new Promise<{ code: number }>((complete, fail) => {
        resolve = complete
        reject = fail
      })
    )
    await flow.start('v5.9.0', {})
    receive({ type: 'progress', snapshot: snapshot('downloading') })
    const switching = flow.switchToCnb()
    receive({ type: 'progress', snapshot: snapshot('switchingSource') })
    expect(flow.status.value).toBe('switchingSource')
    expect(flow.modalVisible.value).toBe(true)
    expect(boundary.finishDownload).not.toHaveBeenCalled()
    if (terminal === 'completed')
      receive({ type: 'progress', snapshot: snapshot('downloading', 'CNB') })
    receive({
      type: terminal,
      snapshot: {
        ...snapshot(terminal, 'CNB'),
        message: terminal === 'failed' ? 'precheck failed' : null,
      },
    })
    if (terminal === 'completed') resolve({ code: 200 })
    else reject(new Error('precheck failed'))
    await switching
    expect(flow.status.value).toBe(terminal)
    expect(flow.modalVisible.value).toBe(true)
    expect(boundary.finishDownload).toHaveBeenCalledExactlyOnceWith('CNB', terminal)
    if (terminal === 'failed') expect(flow.failureReason.value).toBe('precheck failed')
  }
)

it('换源途中允许用户取消，并由取消事件结束同一次下载', async () => {
  // 取消优先于尚未返回的换源请求，迟到的请求结果不能重新打开下载窗口。
  let reject!: (error: unknown) => void
  boundary.switchToCnb.mockReturnValue(
    new Promise<{ code: number }>((_complete, fail) => {
      reject = fail
    })
  )
  boundary.cancel.mockImplementation(async () => {
    receive({ type: 'cancelled', snapshot: snapshot('cancelled') })
    return { code: 200 }
  })
  await flow.start('v5.9.0', {})
  receive({ type: 'progress', snapshot: snapshot('downloading') })
  const switching = flow.switchToCnb()
  receive({ type: 'progress', snapshot: snapshot('switchingSource') })
  await flow.cancel()
  reject(new DOMException('cancelled', 'AbortError'))
  await switching
  expect(flow.status.value).toBe('idle')
  expect(flow.modalVisible.value).toBe(false)
  expect(boundary.finishDownload).toHaveBeenCalledExactlyOnceWith('GitHub', 'cancelled')
})

it('慢速提示被晚点时，仅提示换源被拒，不把正在准备的升级改成失败', async () => {
  await flow.start('v5.9.0', {})
  receive({ type: 'progress', snapshot: snapshot('downloading') })
  boundary.switchToCnb.mockRejectedValueOnce(new Error('没有可切换的更新下载'))
  boundary.status.mockResolvedValueOnce({ ...snapshot('preparing'), message: '正在准备候选' })
  await flow.switchToCnb()
  expect(flow.status.value).toBe('preparing')
  expect(flow.failureReason.value).not.toContain('没有可切换')
  expect(boundary.finishDownload).not.toHaveBeenCalled()
})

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
  const recalculating = flow.retryPreflight()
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

it.each(['wait', 'stop'] as const)('确认前不下载，%s 只发送所显示的操作编号一次', async policy => {
  let finish!: () => void
  boundary.start.mockReturnValueOnce(
    new Promise(resolve => {
      finish = () => resolve({ code: 200 })
    })
  )
  const started = flow.start('v5.9.0', {})
  receive({ type: 'progress', snapshot: snapshot('preparing') })
  const plan = {
    operationId: 'visible-id',
    choices: [],
    changes: { uninstalls: [], resolved: [] },
    taskCount: null,
  }
  receive({ type: 'progress', snapshot: { ...snapshot('confirming'), plan } })
  expect(flow.upgradePlan.value).toEqual(plan)
  expect(flow.modalVisible.value).toBe(true)
  expect(boundary.confirm).not.toHaveBeenCalled()
  expect(boundary.started).not.toHaveBeenCalled()
  await Promise.all([flow.confirmUpgrade(policy), flow.confirmUpgrade('stop')])
  expect(boundary.confirm).toHaveBeenCalledExactlyOnceWith(plan.operationId, policy)
  receive({ type: 'progress', snapshot: snapshot('preparing') })
  expect(flow.upgradePlan.value).toBeUndefined()
  receive({ type: 'progress', snapshot: snapshot('downloading') })
  receive({ type: 'downloaded', snapshot: snapshot('downloading') })
  receive({ type: 'progress', snapshot: snapshot('preparing') })
  receive({ type: 'progress', snapshot: snapshot('installing') })
  finish()
  await started
  expect(flow.status.value).toBe('installing')
  expect(boundary.finishDownload).toHaveBeenCalledExactlyOnceWith('GitHub', 'completed')
})
it('预览时取消不产生下载结果或安装请求', async () => {
  let finish!: () => void
  boundary.start.mockReturnValueOnce(
    new Promise(resolve => {
      finish = () => resolve({ code: 200 })
    })
  )
  const started = flow.start('v5.9.0', {})
  receive({ type: 'progress', snapshot: snapshot('confirming') })
  boundary.cancel.mockResolvedValueOnce({ code: 200 })
  await flow.cancel()
  finish()
  await started
  expect(flow.status.value).toBe('idle')
  expect(boundary.confirm).not.toHaveBeenCalled()
  expect(boundary.finishDownload).not.toHaveBeenCalled()
})

it('读取设置失败与第一帧之前取消不虚报；零字节下载请求真正失败仍统计', async () => {
  boundary.start.mockRejectedValueOnce(new Error('读取更新设置失败'))
  await flow.start('v5.9.0', {})
  expect(flow.preflightFailed.value).toBe(true)
  expect(flow.failureReason.value).toBe('读取更新设置失败')
  expect(boundary.started).not.toHaveBeenCalled()
  expect(boundary.finishDownload).not.toHaveBeenCalled()

  let finishRequest!: (value: { code: number }) => void
  boundary.start.mockReturnValueOnce(
    new Promise(resolve => {
      finishRequest = resolve
    })
  )
  const started = flow.start('v5.9.0', {})
  expect(flow.status.value).toBe('requesting')
  await flow.cancel()
  expect(boundary.cancel).not.toHaveBeenCalled()
  receive({ type: 'progress', snapshot: snapshot('preparing') })
  let finishCancel!: (value: { code: number }) => void
  boundary.cancel.mockReturnValueOnce(
    new Promise(resolve => {
      finishCancel = resolve
    })
  )
  const cancelling = flow.cancel()
  expect(flow.status.value).toBe('cancellingPreparation')
  finishCancel({ code: 200 })
  await cancelling
  finishRequest({ code: 200 })
  await started
  expect(boundary.started).not.toHaveBeenCalled()
  expect(boundary.finishDownload).not.toHaveBeenCalled()

  await flow.start('v5.9.0', {})
  receive({ type: 'progress', snapshot: snapshot('downloading') })
  receive({ type: 'failed', snapshot: { ...snapshot('failed'), message: '连接被拒绝' } })
  expect(flow.preflightFailed.value).toBe(false)
  expect(boundary.started).toHaveBeenCalledExactlyOnceWith('GitHub')
  expect(boundary.finishDownload).toHaveBeenCalledExactlyOnceWith('GitHub', 'failed')
})
