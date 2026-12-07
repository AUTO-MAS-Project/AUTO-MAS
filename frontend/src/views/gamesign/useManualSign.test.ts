import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { useManualSign } from './useManualSign'

const { sign, warning, success, track } = vi.hoisted(() => ({
  sign: vi.fn(),
  warning: vi.fn(),
  success: vi.fn(),
  track: vi.fn(),
}))

vi.mock('@/api', () => ({ Service: { manualGameSignApiToolsSignPost: sign } }))
vi.mock('ant-design-vue', () => ({ message: { warning, success, error: vi.fn() } }))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/utils/environment', () => ({ isDevelopmentEnvironment: false }))

describe('手动签到提示与遥测', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.stubGlobal('window', {
      electronAPI: {
        getLogger: () => ({ warn: vi.fn(), error: vi.fn() }),
        analytics: { getContext: async () => 1, trackEvent: track },
      },
    })
  })
  afterEach(() => vi.unstubAllGlobals())

  it.each([
    [409, 'error', '签到正在执行', 'blocked', '签到正在执行'],
    [409, 'error', '暂不接受新任务', 'blocked', '暂不接受新任务'],
    [409, 'error', '', 'blocked', 'core.gamesign.toast.autoSignRunning'],
    [200, 'cancelled', '本次签到已取消', 'cancelled', '本次签到已取消'],
    [200, 'warning', '通知未送达', 'partial', 'core.gamesign.toast.signPartialNotify'],
  ] as const)('%s %s %s', async (code, status, message, outcome, toast) => {
    sign.mockResolvedValue({ code, status, message })
    const finished = vi.fn()
    const { run, signLoading } = useManualSign(finished)
    await run()
    expect(signLoading.value).toBe(false)
    expect(warning).toHaveBeenCalledWith(toast)
    expect(success).not.toHaveBeenCalled()
    expect(finished).toHaveBeenCalledTimes(outcome === 'partial' ? 1 : 0)
    expect(track).toHaveBeenCalledTimes(1)
    expect(track).toHaveBeenCalledWith(1, {
      name: 'game_sign_requested',
      props: expect.objectContaining({ outcome, trigger_kind: 'manual' }),
    })
  })
})
