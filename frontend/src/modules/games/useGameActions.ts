import { triggerBusy } from '@/platform/services/backgroundTasks'
import { computed, onScopeDispose, readonly, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import type { ComponentHint } from '@/api'
import { createDeclarativeI18n } from '@/plugin-host/declarative/declarativeI18n'
import { useConfirm } from '@/shared/composables/useConfirm'
import { useGameTriggers } from '@/platform/games/useGameTriggers'
import { useGamesApi } from '@/platform/games/useGamesApi'
import { usePluginRegistry } from '@/platform/plugins/usePluginScriptTypes'
import type { PluginUiEditor } from '@/plugin-host/runtime/usePluginUiRuntime'
import type { GameRow } from '@/platform/games/games'
import { compatibleWheel, indexPluginScriptTypes } from '@/platform/plugins/pluginScriptTypes'
import { gameGroups } from './gamePresentation'
import { useGameActionText } from './useGameActionText'

export function useGameActions(game: () => GameRow) {
  const { t, te, locale } = useI18n()
  const { confirm } = useConfirm()
  const api = useGamesApi()
  const operations = useGameTriggers()
  const registry = usePluginRegistry()
  const text = useGameActionText('game', game)
  const groups = computed(() => gameGroups(game()))
  const actionTitle = computed(
    () =>
      createDeclarativeI18n(
        t,
        te,
        locale.value,
        'plugins.' + game().type.pluginName + '.config',
        'game'
      ).config('action.label') ?? t('core.games.actions')
  )
  const mounts = computed(() => indexPluginScriptTypes(registry.data.value?.data).gamePanels)
  const wheel = computed(() =>
    game().document.action && game().document.ui?.hints?.action?.some(hint => hint.state)
      ? compatibleWheel(mounts.value.get(game().type.pluginName))
      : undefined
  )
  const lifetime = new AbortController()
  onScopeDispose(() => lifetime.abort())

  async function run(
    hint: ComponentHint,
    canRun?: () => boolean
  ): Promise<'success' | 'cancelled' | 'error'> {
    const field = hint.field
    if (!field || !hint.editable || hint.state !== 'idle') return 'error'
    const uid = game().uid
    const mount = wheel.value
    const title = text(field, undefined, 'confirm').trim()
    if (
      title &&
      !(await confirm({
        title,
        description: text(field, undefined, 'tip'),
        tone: 'warning',
        signal: lifetime.signal,
      }))
    )
      return 'cancelled'
    const current = groups.value.actions.find(action => action.field === field)
    if (
      lifetime.signal.aborted ||
      game().uid !== uid ||
      mount?.activationId !== wheel.value?.activationId ||
      !current?.editable ||
      current.component !== hint.component ||
      current.state !== 'idle' ||
      (canRun && !canRun())
    )
      return 'cancelled'
    try {
      return await operations.run(game(), uid, field, {
        panel: canRun ? mount : undefined,
      })
    } catch (error) {
      message.error(String(error))
      return 'error'
    }
  }

  const revision = ref(0)
  watch(
    () => game().document.ui?.maintenance,
    () => revision.value++
  )
  const editor = computed<PluginUiEditor>(() => ({
    locale: locale.value,
    locked: !!game().document.ui?.in_use,
    busy: groups.value.actions.some(action => triggerBusy(action)),
    groups: [{ name: 'action', hints: groups.value.actions }],
    values: readonly({ ui: { maintenance: game().document.ui?.maintenance } }),
    configRevision: revision.value,
    save: async () => ({ ok: false, code: 'read_only', message: 'read_only' }),
    runAction: (group, hint, canRun) =>
      group === 'action' ? run(hint, canRun) : Promise.resolve('error'),
    notify: (severity, text) => message[severity](text),
  }))
  async function refresh() {
    const [result] = await Promise.all([registry.refetch(), api.refresh()])
    return result.isSuccess && !!wheel.value
  }
  return {
    configGroups: computed(() => groups.value.configGroups),
    buttons: computed(() => groups.value.buttons),
    actionTitle,
    editor,
    wheel,
    run,
    refresh,
  }
}
