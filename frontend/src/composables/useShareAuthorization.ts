import { ref } from 'vue'
import { Service, type ShareAuthStatusOut } from '@/api'
import { translate as t } from '@/i18n'

export type ShareAuthStatus = ShareAuthStatusOut['authStatus']

export interface ShareAuthState {
  status: ShareAuthStatus
  username: string
  displayName: string
  userCode: string
  verificationUri: string
  interval: number
  message: string
}

export const IDLE_SHARE_AUTH: ShareAuthState = {
  status: 'idle' as ShareAuthStatus,
  username: '',
  displayName: '',
  userCode: '',
  verificationUri: '',
  interval: 5,
  message: '',
}

// 只有被拒绝或已过期时后端才会带回可展示的原因，其余状态的 message 是通用的成功文案
const RESULT_STATUSES: ShareAuthStatus[] = ['denied', 'expired'] as ShareAuthStatus[]

const toAuthState = (response: ShareAuthStatusOut): ShareAuthState => ({
  status: response.authStatus,
  username: response.username ?? '',
  displayName: response.displayName ?? '',
  userCode: response.userCode ?? '',
  verificationUri: response.verificationUri ?? '',
  interval: response.interval ?? 5,
  message: RESULT_STATUSES.includes(response.authStatus) ? (response.message ?? '') : '',
})

// 分享弹窗和主题商店共用后台设备会话；先完成旧撤销，再申请新设备码。
let shareAuthTail: Promise<unknown> = Promise.resolve()

const queueShareAuthAction = <T>(action: () => Promise<T>): Promise<T> => {
  const run = shareAuthTail.then(action, action)
  shareAuthTail = run.then(
    () => undefined,
    () => undefined
  )
  return run
}

export function useShareAuthorization(panel?: { canAccess: () => boolean; signal: AbortSignal }) {
  const canAccess = () => !panel || (!panel.signal.aborted && panel.canAccess())
  // 标识只保留在宿主闭包中。普通 HTTP 页面也支持 getRandomValues。
  const scope = panel
    ? {
        ownerId: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte =>
          byte.toString(16).padStart(2, '0')
        ).join(''),
      }
    : undefined
  let pending = false
  let revision = 0
  const loading = ref(false)
  const error = ref<string | null>(null)

  const runAuthCall = async (
    call: () => Promise<ShareAuthStatusOut>,
    starting = false
  ): Promise<ShareAuthState | null> => {
    // 设备授权操作可能排在其他窗口的撤销之后，实际发请求时再确认面板仍可写。
    if (!canAccess()) return null
    error.value = null
    const request = starting ? ++revision : revision
    try {
      const response = await call()
      // 发起请求可能在面板失效后才成功。先记下待撤销状态，再丢弃对旧视图的更新。
      if (response.code === 200 && request === revision) {
        if (starting) pending = response.authStatus === 'pending'
        else if (response.authStatus !== 'pending') pending = false
      }
      if (!canAccess()) return null
      if (response.code !== 200) {
        error.value = response.message || t('core.edit.share.startFailed')
        return null
      }
      return toAuthState(response)
    } catch (err) {
      if (!canAccess()) return null
      error.value = err instanceof Error ? err.message : t('core.edit.share.startFailed')
      return null
    }
  }

  const getShareAuthStatus = async () => {
    if (!canAccess()) return null
    await shareAuthTail
    return runAuthCall(() => Service.getShareAuthStatusApiShareAuthStatusPost(scope))
  }

  const startShareAuth = async () => {
    if (!canAccess()) return null
    loading.value = true
    try {
      return await queueShareAuthAction(() =>
        runAuthCall(() => Service.startShareAuthApiShareAuthStartPost(scope), true)
      )
    } finally {
      loading.value = false
    }
  }

  // 轮询不占用变更队列，慢轮询期间仍可取消；后端会丢弃过期设备会话的结果。
  const pollShareAuth = () => runAuthCall(() => Service.pollShareAuthApiShareAuthPollPost(scope))

  const cancelShareAuth = async () => {
    if (!canAccess()) return null
    return queueShareAuthAction(() =>
      runAuthCall(() => Service.cancelShareAuthApiShareAuthCancelPost(scope))
    )
  }

  // teardown 先收回面板权限。只有宿主能在队列中等待已发出的启动/撤销完成后收尾。
  panel?.signal.addEventListener(
    'abort',
    () => {
      void queueShareAuthAction(async () => {
        if (!pending) return
        const result = await Service.cancelShareAuthApiShareAuthCancelPost(scope)
        if (result.code !== 200) throw new Error('cancel_failed')
      }).catch(() => {
        window.electronAPI?.getLogger('配置中心').warn('未能撤销离开页面时等待中的设备授权')
      })
    },
    { once: true }
  )

  return {
    idle: { ...IDLE_SHARE_AUTH },
    loading,
    error,
    getShareAuthStatus,
    startShareAuth,
    pollShareAuth,
    cancelShareAuth,
  }
}
