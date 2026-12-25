import { computed, ref, type Ref } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import type { DeclarativeHint } from './useDeclarativeOptions'
import { activeActions } from '@/platform/services/backgroundTasks'
import type { ConfigUpdateOut, UiHintsMap } from '@/api'
import { OperationResultError, usePluginApi } from '../../platform/plugins/usePluginApi'
import { apiErrorMessage } from '@/platform/api/apiResult'
import { useConfirm } from '../../shared/composables/useConfirm'
import type { PluginUiActivation } from '@/platform/plugins/pluginUiRequests'
import type {
  SettingsValues,
  SettingsChange,
  usePluginSettingsDraft,
} from '@/platform/plugins/usePluginSettingsDraft'

export function useDeclarativeActions(
  configUid: Readonly<Ref<string>>,
  saving: Readonly<Ref<boolean>>,
  refresh: () => Promise<unknown>,
  hints: () => UiHintsMap | null | undefined,
  write: (data: SettingsValues, activation?: PluginUiActivation) => Promise<ConfigUpdateOut>,
  draft?: ReturnType<typeof usePluginSettingsDraft>
) {
  const { t } = useI18n()
  const { runConfigAction } = usePluginApi()
  const { confirm } = useConfirm()
  const runningKey = ref<string | null>(null)
  const activeFields = computed(() =>
    activeActions(hints()).map(item => `${item.group}.${item.field}`)
  )

  const runAction = async (
    group: string,
    hint: DeclarativeHint,
    owner?: SettingsChange,
    wheel?: { activation: PluginUiActivation; canRun: () => boolean }
  ) => {
    // 仅提交当前按钮字段的触发值，等待后台操作结果并重新加载配置，执行期间阻止重复操作。
    const field = hint.field
    if (
      !field ||
      !configUid.value ||
      hint.editable !== true ||
      runningKey.value ||
      saving.value ||
      activeFields.value.includes(`${group}.${field}`)
    )
      return 'error'
    const uid = configUid.value
    runningKey.value = `${group}.${field}`
    try {
      const dirty =
        owner &&
        draft?.changes.value.some(
          change => change.group === owner.group && change.field === owner.field
        )
      if (
        dirty &&
        !(await confirm({
          title: t('core.edit.youHaveUnsavedChanges'),
          okText: t('core.edit.discardChanges'),
          cancelText: t('core.edit.keepEditing'),
          tone: 'warning',
        }))
      )
        return 'cancelled'
      if (uid !== configUid.value || (wheel && !wheel.canRun())) return 'cancelled'
      const result = await runConfigAction(`${group}.${field}`, () =>
        write({ [group]: { [field]: true } }, wheel?.activation)
      )
      message.success(result.message || t('core.plugins.actionComplete'))
      if (configUid.value === uid) {
        if (dirty) draft!.discardField(owner.group, owner.field)
        await refresh()
      }
      return 'success'
    } catch (error) {
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
      return error instanceof OperationResultError && error.outcome === 'cancelled'
        ? 'cancelled'
        : 'error'
    } finally {
      runningKey.value = null
    }
  }

  return { activeFields, runningKey, runAction }
}
