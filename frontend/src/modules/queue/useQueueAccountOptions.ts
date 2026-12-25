import type { ComputedRef } from 'vue'
import { fetchTaskUsers } from '@/platform/tasks/useTaskOptions'
import type { TaskScopeUser } from '@/platform/tasks/taskSelection'
import { translate as t } from '@/platform/i18n'
import { useConfigQuery } from '@/platform/config/configUiSync'

type AccountOptions = { users: TaskScopeUser[]; failed: boolean }

export function summarizeQueueAccounts(userIds: string[] | null, options?: AccountOptions) {
  if (options?.failed) return t('core.queue.accounts.loadFailed')
  if (!userIds)
    return t(options?.users.length === 0 ? 'core.queue.accounts.empty' : 'core.queue.accounts.all')
  if (!options) return t('core.scheduler.scope.loading')
  const names = options.users.filter(user => userIds.includes(user.uid)).map(user => user.name)
  if (!names.length) return t('core.queue.accounts.unavailable')
  const preview = names.slice(0, 2).join(', ')
  const more = names.length - Math.min(2, names.length)
  const summary = more ? `${preview} +${more}` : preview
  const unavailable = userIds.length - names.length
  return unavailable
    ? t('core.queue.accounts.partiallyUnavailable', { summary, count: unavailable })
    : summary
}

export function useQueueAccountOptions(scriptIds: ComputedRef<string[]>) {
  return useConfigQuery({
    queryKey: () => ['config', 'queue-account-options', ...scriptIds.value],
    enabled: () => scriptIds.value.length > 0,
    queryFn: async ({ queryKey }) => {
      const uiSources: string[] = []
      const options = await Promise.all(
        (queryKey.slice(2) as string[]).map(async (scriptId): Promise<[string, AccountOptions]> => {
          try {
            const snapshot = await fetchTaskUsers(scriptId)
            uiSources.push(...(snapshot.uiSources ?? []))
            return [scriptId, { users: snapshot.users, failed: false }]
          } catch {
            return [scriptId, { users: [], failed: true }]
          }
        })
      )
      return { options: Object.fromEntries(options), uiSources }
    },
  })
}
