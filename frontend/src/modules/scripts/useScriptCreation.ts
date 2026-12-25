import { ref } from 'vue'
import { message } from 'ant-design-vue'
import { translate as t } from '@/platform/i18n'
import { useScriptApi } from '@/platform/scripts/useScriptApi'
import { useUserApi } from '@/platform/scripts/useUserApi'
import { fetchPluginScriptTypes } from '@/platform/plugins/usePluginScriptTypes'
import type { useTemplateApi } from '@/modules/scripts/useTemplateApi'
import type { useMaaFWEmbeddedApi } from '@/platform/plugins/useMaaFWEmbeddedApi'
import { useScriptEditorNavigation } from '@/modules/scripts/scriptEditorRoutes'
import { isMfwFamily, type ScriptCreateRequest } from './components/scriptCreateFlow'
import type { ScriptType } from '@/platform/scripts/script'
import type { ScriptListItem } from '@/modules/scripts/scriptListModel'
import { analyticsScriptType, beginAnalyticsOperation } from '@/platform/telemetry/analytics'
import type { AnalyticsEventProps } from '@/platform/telemetry/analyticsTypes'

interface CreationOptions {
  reloadScripts(): Promise<void>
  closeDialog(): void
  importTemplate: ReturnType<typeof useTemplateApi>['importScriptFromTemplate']
  cloneProject: ReturnType<typeof useMaaFWEmbeddedApi>['cloneEmbedded']
}

const usesFirstAccountWizard = async (type: ScriptType) =>
  (await fetchPluginScriptTypes()).byScriptKey.get(type)?.firstAccountMode === 'wizard'

/** 新建、模板导入、项目复用与复制的完整流程；基础记录创建不等于导入完成。 */
export function useScriptCreation(options: CreationOptions) {
  const openEditor = useScriptEditorNavigation()
  const { addScript, deleteScript } = useScriptApi()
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
    const type = request.kind === 'new' || request.kind === 'mfw-reuse' ? request.type : 'General'
    const create_kind =
      request.kind === 'general-template'
        ? 'template'
        : request.kind === 'mfw-reuse'
          ? 'reuse'
          : 'new'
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
      if (request.kind === 'general-template') {
        const imported = await options.importTemplate(result.scriptId, request.template)
        if (!imported) {
          outcome = (await deleteScript(result.scriptId)) ? 'failure' : 'partial'
          await options.reloadScripts()
          return
        }
        message.success(
          t('core.scripts.toast.createdFromTemplate', { name: request.template.displayName })
        )
      }

      // MFW 由引导末尾创建或导入首个账号，普通托管在进入配置前创建。
      if (
        isMfwFamily(type) ||
        (await addUser(result.scriptId, { playSuccessSound: false }))?.userId
      )
        outcome = 'success'
      if (request.kind === 'general-template') await options.reloadScripts()
      options.closeDialog()
      navigate(result.scriptId, type, request.kind === 'general-template' ? undefined : result.data)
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
      if (openEditor(script.type, 'userAdd', { scriptId })) return
      const user = await addUser(scriptId)
      if (user?.userId) openEditor(script.type, 'user', { scriptId, userId: user.userId })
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
