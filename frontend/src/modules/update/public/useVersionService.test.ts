import { beforeEach, afterEach, expect, it, vi } from 'vite-plus/test'
import { message } from 'ant-design-vue'
import zhCN from '../../../../../res/i18n/zh_CN.json'

vi.mock('ant-design-vue', () => ({ message: { warning: vi.fn() } }))
vi.mock('@/api', () => ({ Service: {} }))
vi.mock('@/platform/update/useUpdateChecker', () => ({
  readUpdatePauseState: vi.fn(),
  requestUpdateCheck: vi.fn(),
}))
const check = vi.fn()

beforeEach(() => {
  vi.resetModules()
  vi.clearAllMocks()
  vi.stubGlobal('window', {
    electronAPI: {
      checkRuntimeBackendUpdate: check,
      getLogger: () => ({ debug: vi.fn() }),
    },
  })
})
afterEach(() => vi.unstubAllGlobals())

it('托管时从 Runtime 状态读取提交，无需业务版本接口', async () => {
  const currentCommit = 'a'.repeat(40)
  vi.stubGlobal('window', {
    electronAPI: {
      getLogger: () => ({ debug: vi.fn(), error: vi.fn() }),
      getRuntimeLaunchMode: async () => ({ mode: 'managed' }),
      backendStatus: async () => ({ currentCommit }),
    },
  })
  const flow = await import('./useVersionService')
  await flow.getBackendVersion()
  expect(flow.backendUpdateInfo.value?.current_hash).toBe(currentCommit)
})

it('预检失败显示原因，同一失败不重复提醒；拒绝即作废就绪提示，成功后允许再次提醒', async () => {
  const { i18n } = await import('@/platform/i18n')
  i18n.global.mergeLocaleMessage('zh-CN', zhCN)
  i18n.global.locale.value = 'zh-CN'
  const flow = await import('./useVersionService')
  const failure = {
    updateAvailable: true,
    staged: false,
    remoteCommit: 'b'.repeat(40),
    precheckError: 'adapter requires dependency<2',
    error: 'adapter requires dependency<2',
  }
  check.mockResolvedValue(failure)
  await flow.checkRuntimeBackendUpdate()
  await flow.checkRuntimeBackendUpdate()
  expect(message.warning).toHaveBeenCalledTimes(1)
  expect(message.warning).toHaveBeenCalledWith(
    expect.objectContaining({
      content: expect.stringContaining('adapter requires dependency<2'),
    })
  )
  expect(flow.runtimeBackendUpdateAvailable.value).toBe(false)
  check.mockResolvedValue({ updateAvailable: true, staged: true, commitMessage: 'ready' })
  await flow.checkRuntimeBackendUpdate()
  expect(flow.runtimeBackendUpdateAvailable.value).toBe(true)
  expect(flow.runtimeBackendUpdateBlocked.value).toBeNull()
  check.mockResolvedValue(failure)
  await flow.checkRuntimeBackendUpdate()
  expect(message.warning).toHaveBeenCalledTimes(2)
  // 主进程有待换入的候选时总是报就绪；收到拒绝说明已无候选，旧的「重启应用」不能残留。
  expect(flow.runtimeBackendUpdateAvailable.value).toBe(false)
  expect(flow.runtimeBackendUpdateBlocked.value).toEqual({
    reason: 'adapter requires dependency<2',
    requiresFullUpgrade: false,
  })
  // 瞬时错误不改动现有结论。
  check.mockResolvedValue({ updateAvailable: false, error: 'network' })
  await flow.checkRuntimeBackendUpdate()
  expect(flow.runtimeBackendUpdateBlocked.value).not.toBeNull()
})

it('被拒后重新检查：SDK 变化同时刷新整包版本，求解冲突只重查热更并保留明细', async () => {
  const { i18n } = await import('@/platform/i18n')
  i18n.global.mergeLocaleMessage('zh-CN', zhCN)
  i18n.global.locale.value = 'zh-CN'
  const checker = await import('@/platform/update/useUpdateChecker')
  const flow = await import('./useVersionService')
  const conflictReport = { outcome: 'unsolvable', conflicts: [{ packageName: 'dep' }] }
  check.mockResolvedValue({
    updateAvailable: true,
    staged: false,
    precheckError: '插件依赖冲突',
    conflictReport,
    error: '插件依赖冲突',
  })
  await flow.checkRuntimeBackendUpdate()
  expect(flow.runtimeBackendUpdateBlocked.value).toEqual({
    reason: '插件依赖冲突',
    requiresFullUpgrade: false,
    conflictReport,
  })
  await flow.recheckBlockedBackendUpdate()
  expect(check).toHaveBeenCalledTimes(2)
  expect(checker.requestUpdateCheck).not.toHaveBeenCalled()

  check.mockResolvedValue({
    updateAvailable: true,
    staged: false,
    requiresFullUpgrade: true,
    precheckError: '此后端更新改变了插件 SDK',
    error: '此后端更新改变了插件 SDK',
  })
  await flow.checkRuntimeBackendUpdate()
  vi.mocked(checker.requestUpdateCheck).mockResolvedValue({ if_need_update: true } as never)
  await flow.recheckBlockedBackendUpdate()
  expect(checker.requestUpdateCheck).toHaveBeenCalledOnce()
  expect(flow.updateInfo.value).toMatchObject({ if_need_update: true })
})
