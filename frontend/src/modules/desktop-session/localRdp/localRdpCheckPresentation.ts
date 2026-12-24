import type { LocalRdpCheck } from '../../../../electron/services/localRdpProtocol'

const checkStyles = {
  ok: ['checkOk', 'success'],
  warning: ['checkWarning', 'warning'],
  error: ['checkError', 'error'],
  delegated: ['checkDelegated', 'default'],
} as const

export function localRdpCheckStyle(check: LocalRdpCheck, externallyManaged = false) {
  if (externallyManaged) {
    if (check.key === 'wrapper' && check.status === 'ok') return ['checkExternal', 'success']
    // 保留系统实况，不让观察结果改变外部接管的归属状态。
    if (check.key === 'term_service' || check.key === 'listener')
      return ['checkReference', 'default']
  }
  return checkStyles[check.status]
}
