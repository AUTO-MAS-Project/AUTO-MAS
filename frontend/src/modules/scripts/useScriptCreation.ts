import { ref } from 'vue'
import { message } from 'ant-design-vue'
import { translate as t } from '@/core/i18n'
import { useScriptApi } from '@/core/scripts/useScriptApi'
import { useUserApi } from '@/core/scripts/useUserApi'
import { fetchPluginScriptTypes } from '@/core/plugins/usePluginScriptTypes'
import type { useMaaFWEmbeddedApi } from '@/core/plugins/useMaaFWEmbeddedApi'
import { useScriptEditorNavigation } from '@/modules/scripts/scriptEditorRoutes'
import { isMfwFamily, type ScriptCreateRequest } from './components/scriptCreateFlow'
import type { ScriptType } from '@/core/scripts/script'
import type { ScriptListItem } from '@/modules/scripts/scriptListModel'
import { analyticsScriptType, beginAnalyticsOperation } from '@/core/telemetry/analytics'
import type { AnalyticsEventProps } from '@/core/telemetry/analyticsTypes'

interface CreationOptions {
  reloadScripts(): Promise<void>
  closeDialog(): void
  cloneProject: ReturnType<typeof useMaaFWEmbeddedApi>['cloneEmbedded']
}

const usesFirstAccountWizard = async (type: ScriptType) =>
  (await fetchPluginScriptTypes()).byScriptKey.get(type)?.firstAccountMode === 'wizard'

/** 托管创建、项目复用和复制。专项引导由自己的 setup 页面完成。 */
export function useScriptCreation(options: CreationOptions) {
  const openEditor = useScriptEditorNavigation()
  const { addScript } = useScriptApi()
  const { addUser } = useUserApi()
  const logger = window.electronAPI.getLogger('脚本创建')
  const addLoading = ref(false)
  const copyingScriptId = ref<string | null>(null)
  const navigate = (scriptId: string, type: ScriptType, data?: Record<string, unknown>) => {
    const state = data
      ? { scriptData: { id: scriptId, type, config: JSON.parse(JSON.stringify(data)) } }
      : undefined
    openEditor(type, isMfwFamily(type) ? 'setup' : 'script', { id: scriptId }, state)
  }

  const submit = async (request: ScriptCreateRequest) => {
    const operation = beginAnalyticsOperation('script_create_finished')
    const type = request.type
    const create_kind = request.kind === 'mfw-reuse' ? 'reuse' : 'new'
    let outcome: AnalyticsEventProps['script_create_finished']['outcome'] = 'failure'
    addLoading.value = true
    try {
      const wizard =
        request.kind === 'new' && !isMfwFamily(type) && (await usesFirstAccountWizard(type))
      const result = await addScript(type)
      if (!result) return
      outcome = 'partial'
      if (wizard) {
        outcome = 'success'
        options.closeDialog()
        openEditor(type, 'setup', { id: result.scriptId })
        return
      }
      if (request.kind === 'mfw-reuse') {
        try {
          const { message: text } = await options.cloneProject(
            result.scriptId,
            request.sourceScriptId
          )
          outcome = 'success'
          if (text) message.success(text)
        } catch (error) {
          const reason = error instanceof Error ? error.message : String(error)
          logger.error(`复用已有脚本的项目失败: ${reason}`)
          message.error(t('core.scripts.toast.reuseFailed', { reason }))
        }
        options.closeDialog()
        navigate(result.scriptId, type)
        return
      }
      // MFW 由引导末尾创建或导入首个账号，普通托管在进入配置前创建。
      if (
        isMfwFamily(type) ||
        (await addUser(result.scriptId, { playSuccessSound: false }))?.userId
      )
        outcome = 'success'
      options.closeDialog()
      navigate(result.scriptId, type, result.data)
    } catch (error) {
      logger.error(`创建脚本失败: ${error instanceof Error ? error.message : String(error)}`)
    } finally {
      operation.finish({ create_kind, script_type: analyticsScriptType(type), outcome })
      addLoading.value = false
    }
  }

  const createUser = async (
    script: Pick<ScriptListItem, 'id' | 'type' | 'users' | 'usersLoadError'>
  ) => {
    const scriptId = script.id
    if (addLoading.value) return
    addLoading.value = true
    try {
      if (
        !script.usersLoadError &&
        !script.users.length &&
        (isMfwFamily(script.type) || (await usesFirstAccountWizard(script.type)))
      ) {
        openEditor(script.type, 'setup', { id: scriptId })
        return
      }
      openEditor(script.type, 'userAdd', { scriptId })
    } finally {
      addLoading.value = false
    }
  }

  const copy = async (script: ScriptListItem) => {
    const operation = beginAnalyticsOperation('script_create_finished')
    let outcome: 'success' | 'failure' = 'failure'
    addLoading.value = true
    copyingScriptId.value = script.id
    try {
      const result = await addScript(script.type, script.id)
      if (result) {
        outcome = 'success'
        await options.reloadScripts()
        message.success(t('core.scripts.toast.copied', { name: script.name }))
      }
    } finally {
      operation.finish({
        create_kind: 'copy',
        script_type: analyticsScriptType(script.type),
        outcome,
      })
      addLoading.value = false
      copyingScriptId.value = null
    }
  }
  return { addLoading, copyingScriptId, submit, copy, createUser }
}
