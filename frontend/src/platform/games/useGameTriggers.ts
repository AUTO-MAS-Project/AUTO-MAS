import { useQueryClient } from '@tanstack/vue-query'
import { useI18n } from 'vue-i18n'
import { pluginUiPost, type PluginUiActivation } from '@/platform/plugins/pluginUiRequests'
import { Service, type ConfigUpdateOut } from '@/api'
import { beginAnalyticsOperation } from '@/platform/telemetry/analytics'
import { runGameOperation } from '@/platform/games/gameOperations'
import type { AnalyticsEventProps } from '@/platform/telemetry/analyticsTypes'
import type { GameRow, GameOperation } from '@/platform/games/games'
import { waitForBackgroundTask } from '@/platform/services/backgroundTasks'
import { checkedGameResponse, gameAdapter, GAMES_QUERY_KEY } from './useGamesApi'

type TriggerOptions = { panel?: PluginUiActivation }
type Operation = AnalyticsEventProps['game_operation_result']['operation']
// 遥测仅允许既有枚举。插件自定义字段统一记为 unknown，不上传原始名称。
const knownOperations = new Set<string>([
  'open',
  'close',
  'show',
  'hide',
  'minimize',
  'maximize',
  'refresh',
  'create_instance',
  'delete_instance',
  'install_app',
  'open_store',
  'check_components',
  'check_update',
  'update',
])

/** 提交配置触发器命令并观察后端记录的终态。 */
export function useGameTriggers() {
  const client = useQueryClient()
  const { t } = useI18n()
  const refresh = () => client.invalidateQueries({ queryKey: GAMES_QUERY_KEY })

  function submit(
    gameId: string,
    uid: string,
    group: string,
    field: string,
    value: boolean,
    panel?: PluginUiActivation
  ) {
    const data = { [group]: { [field]: value } }
    if (uid === gameId) {
      const body = { gameId, data }
      return panel
        ? pluginUiPost<ConfigUpdateOut>('/api/games/update', body, panel)
        : Service.updateGameApiGamesUpdatePost(body)
    }
    const body = { gameId, deviceId: uid, data }
    return panel
      ? pluginUiPost<ConfigUpdateOut>('/api/games/device/update', body, panel)
      : Service.updateGameDeviceApiGamesDeviceUpdatePost(body)
  }

  async function run(
    row: GameRow,
    uid: string,
    field: string,
    manual: boolean,
    { panel }: TriggerOptions = {}
  ): Promise<'success' | 'cancelled'> {
    const adapter = gameAdapter(row.type.type)
    const operation = (knownOperations.has(field) ? field : 'unknown') as Operation
    const accepted = manual ? beginAnalyticsOperation('game_operation_result') : null
    const observed = manual ? beginAnalyticsOperation('game_operation_observed_finished') : null
    try {
      const response = await submit(row.uid, uid, 'action', field, true, panel)
      accepted?.finish({
        adapter,
        operation,
        outcome: response.code === 200 ? 'accepted' : 'rejected',
      })
      checkedGameResponse(response)
      if (manual) void refresh()
      const result = await waitForBackgroundTask(response.triggerTasks?.[`action.${field}`])
      if (!result) throw new Error(t('core.plugins.outcomeUnknown'))
      const { state, errorCode, message } = result
      const outcome =
        state === 'succeeded' ? 'success' : state === 'cancelled' ? 'cancelled' : 'failure'
      observed?.finish({ adapter, operation, outcome })
      if (outcome === 'failure') {
        const fallback =
          field === 'close'
            ? t('core.games.closeUnconfirmed')
            : errorCode || t('core.plugins.actionFailed')
        throw new Error(message?.trim() || fallback)
      }
      return outcome
    } catch (error) {
      accepted?.finish({ adapter, operation, outcome: 'unknown' })
      observed?.finish({ adapter, operation, outcome: 'unknown' })
      throw error
    } finally {
      await refresh()
    }
  }
  return {
    run: (row: GameRow, uid: string, field: string, options?: TriggerOptions) =>
      runGameOperation(row.uid, () => run(row, uid, field, true, options)),
    refreshAutomatically: (row: GameRow) => run(row, row.uid, 'refresh', false),
    refreshSnapshot: refresh,
    async cancel({ gameId, configUid, group, field }: GameOperation) {
      try {
        checkedGameResponse(await submit(gameId, configUid, group, field, false))
      } finally {
        await refresh()
      }
    },
  }
}
