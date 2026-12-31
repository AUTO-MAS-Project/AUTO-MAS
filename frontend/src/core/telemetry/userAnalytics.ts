import { beginAnalyticsOperation } from '@/core/telemetry/analytics'
import type { AnalyticsScriptType } from '@/core/telemetry/analyticsTypes'

type UserState = { enabled?: boolean | null; mode?: string | null }
const users = new Map<string, UserState>()
function readState(info: object | null | undefined): UserState {
  return {
    enabled:
      info && 'enabled' in info && typeof info.enabled === 'boolean' ? info.enabled : undefined,
    mode: info && 'mode' in info && typeof info.mode === 'string' ? info.mode : undefined,
  }
}
export function rememberUserAnalytics(
  scriptId: string,
  userId: string,
  info: object | null | undefined
) {
  const key = scriptId + ':' + userId
  if (!users.has(key) && users.size >= 128) users.delete(users.keys().next().value!)
  users.set(key, readState(info))
}
/** 只比较 MAS 自己的启用和配置来源；整表保存中未变的值不重复计作切换。 */
export function beginUserChanges(
  scriptId: string,
  userId: string,
  script_type: AnalyticsScriptType,
  input: object | null | undefined
) {
  const info = readState(input)
  const previous = users.get(scriptId + ':' + userId)
  const status =
    typeof info?.enabled === 'boolean' && previous?.enabled !== info.enabled
      ? beginAnalyticsOperation('user_manage_finished')
      : null
  const base =
    typeof info?.mode === 'string' && previous?.mode !== info.mode
      ? beginAnalyticsOperation('config_mode_changed')
      : null
  const modes = { shared: 'script', independent: 'user', native: 'native' } as const
  return (outcome: 'success' | 'failure' | 'blocked') => {
    status?.finish({
      action: info?.enabled ? 'enable' : 'disable',
      script_type,
      count_bucket: '1',
      outcome,
    })
    base?.finish({
      script_type,
      mode: modes[info?.mode as keyof typeof modes] ?? 'unknown',
      outcome,
    })
    if (outcome === 'success') rememberUserAnalytics(scriptId, userId, { ...previous, ...info })
  }
}
