import {
  computed,
  getCurrentInstance,
  nextTick,
  onMounted,
  onScopeDispose,
  ref,
  shallowRef,
  watch,
  type ComputedRef,
} from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { until } from '@vueuse/core'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { Service, type ConfigUpdateOut } from '@/api'
import {
  declarativeGroups,
  declarativeTables,
  declarativeValues,
  resolveActionOwner,
  visibleGroups,
} from '@/components/declarative/declarativeLayout'
import { compatibleWheel } from '@/utils/pluginScriptTypes'
import { useConfirm } from '@/composables/useConfirm'
import { registerAppCloseGuard } from '@/composables/appCloseGuards'
import { useConfigBackupApi } from '@/composables/useConfigBackupApi'
import { useUserApi } from '@/composables/useUserApi'
import { analyticsPlanType } from '@/composables/usePlanApi'
import { usePluginNativeGuiSession } from '@/composables/useNativeGuiSession'
import type { GameBindingDraft } from '@/composables/useGameBinding'
import { useScriptConfigLock } from '@/composables/useScriptConfigLock'
import { useSaveQueue } from '@/composables/useSaveQueue'
import { useDeclarativeActions } from '@/composables/useDeclarativeActions'
import { useDeclarativeOptions } from '@/composables/useDeclarativeOptions'
import { configOperations, type ConfigOperation } from '@/composables/scriptConfig'
import { useConfigQuery } from '@/services/configUiSync'
import { ApiResponseError, apiErrorMessage, requestApi } from '@/utils/apiResult'
import {
  analyticsConfigSection,
  beginAnalyticsOperation,
  getAnalyticsScriptType,
} from '@/utils/analytics'
import { pluginUiPost, type PluginUiActivation } from '@/utils/pluginUiRequests'
import {
  PLUGIN_BEFORE_LEAVE_TIMEOUT_MS,
  type PluginPanelContext,
  type PluginUiChange,
  type PluginEditorGuard,
  type PluginUiEditor,
  type PluginUiSaveResult,
  type PluginUiTarget,
  type WheelMount,
} from '@/host/usePluginUiRuntime'
import {
  usePluginSettingsDraft,
  type SettingsChange,
  type SettingsValues,
} from '@/composables/usePluginSettingsDraft'

export type ConfigEditorTarget =
  | { mode: 'script' | 'setup'; id: string }
  | { mode: 'plan'; id: string; day?: string }
  | { mode: 'user'; id: string; scriptId: string }

const planShellFields = new Map([['info', ['name', 'mode', 'rotate_days']]])

async function readConfig(target: ConfigEditorTarget) {
  switch (target.mode) {
    case 'setup':
    case 'script':
      return Service.getScriptApiScriptsGetPost({ scriptId: target.id })
    case 'user':
      return Service.getUserApiScriptsUserGetPost({ scriptId: target.scriptId, userId: target.id })
    case 'plan':
      return Service.getPlanApiPlanGetPost({ planId: target.id })
  }
}

function writeConfig(
  target: ConfigEditorTarget,
  data: SettingsValues,
  activation?: PluginUiActivation
) {
  switch (target.mode) {
    case 'setup':
    case 'script': {
      const body = { scriptId: target.id, data }
      return activation
        ? pluginUiPost<ConfigUpdateOut>('/api/scripts/update', body, activation)
        : Service.updateScriptApiScriptsUpdatePost(body)
    }
    case 'user': {
      const body = { scriptId: target.scriptId, userId: target.id, data }
      return activation
        ? pluginUiPost<ConfigUpdateOut>('/api/scripts/user/update', body, activation)
        : Service.updateUserApiScriptsUserUpdatePost(body)
    }
    case 'plan': {
      const body = { planId: target.id, data }
      return activation
        ? pluginUiPost<ConfigUpdateOut>('/api/plan/update', body, activation)
        : Service.updatePlanApiPlanUpdatePost(body)
    }
  }
}

export function useDeclarativeConfigEditor(
  target: ComputedRef<ConfigEditorTarget>,
  sharedConfig?: ComputedRef<boolean>
) {
  const client = useQueryClient()
  const { t, locale } = useI18n()
  const { confirm } = useConfirm()
  // 取消时没有提交结果。校验失败则把具体字段错误原样交还给面板。
  type CheckpointResult = PluginUiSaveResult | undefined
  type CheckpointReason = 'save' | 'leave' | 'restore'
  const checkpoint = shallowRef<{ reason: CheckpointReason; result: Promise<CheckpointResult> }>()
  const saveQueue = useSaveQueue()
  const saving = ref(false)
  // 入队即拦截交互，只有本编辑器的排队请求参与判定。冻结前允许控件完成已开始的异步编辑。
  const exclusive = computed(() => !!checkpoint.value || saveQueue.isSaving.value || saving.value)
  const draft = usePluginSettingsDraft(
    () => saving.value,
    target.value.mode === 'plan'
      ? undefined
      : {
          group: 'game',
          fields: ['game_id', 'device_id', 'unavailable_reason'],
        }
  )
  const saveError = shallowRef<{ message: string; fields?: Set<string> }>()
  const fieldKey = ({ group, field }: SettingsChange) => `${group}.${field}`
  const creatingUser = ref(false)
  const optionsInvalid = ref(false)
  const { addUser } = useUserApi()
  const native = usePluginNativeGuiSession()
  const nativeStopError = ref<string | null>(null)
  watch(native.taskId, id => {
    if (!id) nativeStopError.value = null
  })
  onScopeDispose(() => {
    void native.dispose()
  })
  const { restoreApi: backupApi, ensureBackup } = useConfigBackupApi({
    scriptId: () => (target.value.mode === 'user' ? target.value.scriptId : target.value.id),
    userId: () => (target.value.mode === 'user' ? target.value.id : null),
    logger: window.electronAPI.getLogger('配置归档'),
  })
  let nextReadback: symbol | undefined
  let writing: Promise<ConfigUpdateOut> | undefined
  let atRead: SettingsValues = {}
  const detail = useConfigQuery({
    queryKey: computed(() => ['declarative-config', target.value]),
    queryFn: async ({ queryKey }) => {
      const selected = queryKey[1] as ConfigEditorTarget
      // 通知先于写回执到达时，等写入结算再读。保存入口复用这次读取。
      if (writing) await writing.catch(() => undefined)
      atRead = draft.patch(draft.values)
      const readback = nextReadback
      nextReadback = undefined
      const { data, editor, uiSources, index } = await requestApi(
        () => readConfig(selected),
        t('core.plugins.settingsLoadFailed')
      )
      const document = data[selected.id]
      if (!document) throw new Error(t('core.apiErrors.invalidResponse'))
      const values = declarativeValues(declarativeGroups(document.ui), document)
      // 继承托管时接口省略设备，切回继承不能凭空多出一项待保存修改。
      if (selected.mode === 'user' && values.game?.game_id === '@parent') {
        values.game.device_id ??= '-'
      }
      const info =
        'info' in document ? (document.info as Record<string, unknown> | undefined) : undefined
      return {
        selected,
        operations: configOperations(info),
        planScriptId:
          selected.mode === 'plan' && typeof info?.script_id === 'string'
            ? info.script_id
            : undefined,
        source: info?.mode,
        readback,
        planType:
          selected.mode === 'plan'
            ? analyticsPlanType(index?.find(item => item.uid === selected.id)?.type ?? '')
            : undefined,
        linkedPlanId:
          selected.mode === 'user' &&
          'info' in document &&
          document.info &&
          typeof document.info === 'object' &&
          'plan_id' in document.info &&
          typeof document.info.plan_id === 'string' &&
          document.info.plan_id !== '-'
            ? document.info.plan_id
            : null,
        ui: document.ui,
        editor,
        uiSources,
        hasWebhooks: selected.mode === 'user' && 'custom_webhooks' in document,
        values,
      }
    },
  })
  const currentDetail = computed(() => {
    const current = detail.data.value
    return current && isCurrent(current.selected) ? current : undefined
  })
  const ui = computed(() => currentDetail.value?.ui)
  const nativeActions = computed(() => {
    const mode = target.value.mode
    if (mode === 'plan') {
      const plan = currentDetail.value
      return plan?.planScriptId ? plan.operations.filter(op => op === 'config') : []
    }
    if (mode !== 'user' && !(mode === 'script' && sharedConfig?.value)) return []
    return currentDetail.value?.operations ?? []
  })
  const context = computed(() => currentDetail.value?.editor)
  const configUid = computed(() => context.value?.configUid ?? '')
  watch([configUid, draft.changes], ([uid, changes], [previous]) => {
    if (!saveError.value) return
    // 局部提交被撤销或已重试成功时，不能把失败状态留给无关草稿。
    const { fields } = saveError.value
    const stillDirty = fields
      ? changes.some(item => fields.has(fieldKey(item)))
      : changes.length > 0
    if (uid !== previous || !stillDirty) saveError.value = undefined
  })
  const surface = computed(() => context.value?.frontendSurfaces?.[target.value.mode])
  const wheel = computed(() => compatibleWheel(surface.value))
  const extraPages = computed(() => context.value?.extraPages ?? {})
  const resolveSubPageMount = (pageId: string) => compatibleWheel(extraPages.value[pageId])
  const wheelTarget = computed<PluginUiTarget>(() => {
    const { mode, id } = target.value
    return {
      kind: mode,
      scriptId: mode === 'plan' ? null : mode === 'user' ? target.value.scriptId : id,
      userId: mode === 'user' ? id : null,
      planId: mode === 'plan' ? id : null,
      ...(target.value.mode === 'plan' && target.value.day && { day: target.value.day }),
      configUid: configUid.value,
    }
  })
  const resolveSurfaceMount = () => wheel.value
  const refreshWheel = async (resolveMount = resolveSurfaceMount) => {
    const { isSuccess } = await detail.refetch()
    return isSuccess && !!resolveMount()
  }
  // 宿主管理游戏绑定以及计划名称、排期模式。
  const formGroups = computed(() =>
    declarativeGroups(ui.value).flatMap(group => {
      if (group.name !== 'info' || target.value.mode === 'plan') return [group]
      const hints = group.hints.filter(hint => hint.field !== 'supported_modes')
      return hints.length ? [{ ...group, hints }] : []
    })
  )
  const panelGroups = computed(() => {
    const projected = formGroups.value
    const scoped =
      target.value.mode !== 'plan'
        ? projected.filter(group => group.name !== 'game')
        : projected.map(({ name, hints }) => ({
            name,
            hints: hints.filter(hint => !planShellFields.get(name)?.includes(hint.field ?? '')),
          }))
    // 按编辑中的草稿值实时显隐，切换方式后不需要先保存再回读。
    return visibleGroups(scoped, draft.values)
  })
  const groups = computed(() =>
    target.value.mode === 'plan' ? panelGroups.value : visibleGroups(formGroups.value, draft.values)
  )
  const tables = computed(() => declarativeTables(ui.value))
  const blockOptions = useDeclarativeOptions(
    computed(() => {
      const blockGroups = new Set(
        (context.value?.blocks ?? []).flatMap(block => {
          if (block.kind === 'declarative') return block.groups
          if (block.kind === 'plugin') return block.fallbackGroups
          return []
        })
      )
      return {
        ...draft.values,
        uid: configUid.value,
        pluginName: context.value?.pluginName,
        ui: {
          hints: Object.fromEntries(
            groups.value
              .filter(({ name }) => blockGroups.has(name))
              .map(({ name, hints }) => [name, hints])
          ),
        },
      }
    })
  )
  const backupTargets = computed(() => context.value?.backupTargets ?? [])
  type BackupEvent = 'enter' | 'save' | 'leave'
  function archiveFor(event: BackupEvent, selected = target.value, pools = backupTargets.value) {
    const ids = {
      scriptId: selected.mode === 'user' ? selected.scriptId : selected.id,
      userId: selected.mode === 'user' ? selected.id : null,
    }
    return Promise.all(
      pools
        .filter(pool => (pool.editorEvents ?? ['enter', 'save']).some(item => item === event))
        .map(pool => ensureBackup(pool.key, ids))
    )
  }
  watch(
    configUid,
    (uid, _, onCleanup) => {
      if (!uid) return
      const selected = target.value
      const pools = backupTargets.value
      void archiveFor('enter', selected, pools)
      onCleanup(() => {
        void archiveFor('leave', selected, pools)
      })
    },
    { immediate: true, flush: 'sync' }
  )
  const {
    activeFields,
    runningKey,
    runAction: executeAction,
  } = useDeclarativeActions(
    configUid,
    saving,
    () => detail.refetch(),
    () => ui.value?.hints,
    (data, activation) => writeConfig(target.value, data, activation),
    draft
  )
  const replacingDraft = ref(false)
  // 普通后台回读期间允许继续编辑，只有明确替换草稿的回读需要锁住表单。
  const busy = computed(
    () =>
      replacingDraft.value ||
      creatingUser.value ||
      runningKey.value !== null ||
      native.configLoading.value ||
      !!native.taskId.value ||
      native.stopping.value
  )
  const { configLocked } = useScriptConfigLock(() => {
    const selected = target.value
    if (selected.mode === 'plan') return ''
    return selected.mode === 'user'
      ? { scriptId: selected.scriptId, userId: selected.id }
      : selected.id
  })
  const canEdit = computed(
    () =>
      !!configUid.value &&
      !configLocked.value &&
      !context.value?.locked &&
      !busy.value &&
      !detail.isError.value &&
      !activeFields.value.length
  )
  // 回读期间可发起保存。Checkpoint 等回读完成后再检查权限和差量。
  const canRequestSave = computed(() => canEdit.value && !draft.review.size)
  const canWriteNow = () => canRequestSave.value && !detail.isFetching.value
  const invalidOptions = computed(() =>
    context.value?.blocks != null ? blockOptions.optionsInvalid.value : optionsInvalid.value
  )
  const gameHint = (field: string) => ui.value?.hints?.game?.find(hint => hint.field === field)
  function canSelectDevice(targetId: string) {
    if (targetId === '@parent' || targetId === '-') return false
    const device = gameHint('device_id')
    // 继承时后端不下发设备控件。改选独立目标后可在同一笔中选设备。
    return device
      ? device.editable !== false
      : currentDetail.value?.values.game?.game_id === '@parent'
  }
  const gameBinding: GameBindingDraft = {
    get value() {
      const game = draft.values.game
      return {
        game_id: String(game?.game_id ?? '-'),
        device_id: String(game?.device_id ?? '-'),
        unavailable_reason: String(game?.unavailable_reason ?? ''),
      }
    },
    get disabled() {
      return !canEdit.value || exclusive.value || gameHint('game_id')?.editable !== true
    },
    get deviceDisabled() {
      return !canSelectDevice(this.value.game_id)
    },
    update({ game_id, device_id }) {
      if (this.disabled || (device_id !== '-' && !canSelectDevice(game_id))) return
      draft.update('game', 'game_id', game_id)
      draft.update('game', 'device_id', device_id)
      // 旧目标丢失时两个 ID 可能本来就是 '-'，清除告警也要保留复位意图。
      if (draft.values.game?.unavailable_reason) draft.update('game', 'unavailable_reason', '')
    },
  }
  const fieldEditable = ({ group, field }: SettingsChange) => {
    if (group === 'game' && target.value.mode !== 'plan') {
      if (gameHint('game_id')?.editable !== true) return false
      if (field === 'unavailable_reason') return true
      if (field === 'device_id') {
        return (
          gameHint('device_id')?.editable !== false &&
          (gameBinding.value.device_id === '-' || !gameBinding.deviceDisabled)
        )
      }
    }
    return ui.value?.hints?.[group]?.some(hint => hint.field === field && hint.editable !== false)
  }
  const fieldsEditable = computed(() => draft.changes.value.every(fieldEditable))
  const canSubmit = computed(
    () => canRequestSave.value && !invalidOptions.value && fieldsEditable.value
  )
  const canSave = computed(() => canSubmit.value && draft.dirtyCount.value > 0)
  const saveIssue = computed(() => {
    if (saveError.value) return saveError.value.message
    if (invalidOptions.value) return t('core.plugins.optionUnavailable')
    if (context.value?.locked || !fieldsEditable.value) return t('core.plugins.readOnly')
    return ''
  })

  const configRevision = ref(0)
  // 回读冲突或保存失败时，中止正在等待的导航，避免离页时自动重试。
  let invalidations = 0
  // 写入已成功但回读失败时，下次成功读取仍须对账，即使查询复用了相同的对象。
  let awaitingReadback = false
  // 主动回读和通知走同一入口。提交成功的字段已推进基线，只有未保存的字段需要保留。
  watch(
    [detail.data, detail.dataUpdatedAt],
    ([next], previous) => {
      const last = previous?.[0]
      if (next !== last || awaitingReadback) {
        awaitingReadback = false
        const changed: string[] = []
        draft.reset(next?.values ?? {}, {
          atRead,
          onConflict: replacingDraft.value ? undefined : key => changed.push(key),
          keepDraft:
            !!next?.editor &&
            next.editor.configUid === last?.editor?.configUid &&
            isCurrent(last.selected),
        })
        atRead = {}
        if (changed.length) {
          invalidations++
          message.warning(t('core.plugins.draftConflict', { fields: changed.join(', ') }))
        }
      }
      configRevision.value++
    },
    { immediate: true }
  )

  const pluginLeaveGuards = new Set<PluginEditorGuard>()
  let pendingLeave: Promise<boolean> | undefined
  let closing: AbortController | undefined

  async function runPanelGuards(scope: 'checkpoint' | 'leave' | 'all', signal?: AbortSignal) {
    const deadline = Date.now() + PLUGIN_BEFORE_LEAVE_TIMEOUT_MS
    for (const guard of [...pluginLeaveGuards]) {
      if (signal?.aborted) return false
      if (!pluginLeaveGuards.has(guard)) continue
      if (Date.now() >= deadline) {
        console.error('[useDeclarativeConfigEditor] 插件编辑守卫总耗时超时')
        message.error(t('core.plugins.editorGuardTimeout'))
        return false
      }
      try {
        if (!(await guard(deadline, signal, scope))) return false
      } catch (error) {
        console.error('[useDeclarativeConfigEditor] 插件编辑守卫失败:', error)
        if (!signal?.aborted) message.error(t('core.plugins.editorGuardFailed'))
        return false
      }
    }
    return true
  }

  async function prepareLeave(signal?: AbortSignal) {
    const before = invalidations
    const result = await startCheckpoint('leave', undefined, signal)
    if (!result) return false
    if (signal && (draft.dirtyCount.value > 0 || before !== invalidations))
      await window.electronAPI?.windowFocus?.()
    // 本次离页自己写失败时，仍允许用户确认放弃。此前已开始的保存失败则留页。
    if ((before !== invalidations && result.ok) || signal?.aborted) return false
    if (draft.dirtyCount.value) {
      const discard = await confirm({
        ...(signal && { signal }),
        title: t('core.edit.youHaveUnsavedChanges'),
        description:
          saveIssue.value ||
          Object.values(draft.errors.value).join('\n') ||
          (draft.review.size ? t('core.plugins.reviewSavedField') : t('core.plugins.readOnly')),
        okText: t('core.edit.discardChanges'),
        cancelText: t('core.edit.keepEditing'),
        tone: 'danger',
      })
      if (!discard || signal?.aborted) return false
      // 切换计划模式会复用编辑器，不能依赖页面卸载丢弃草稿。
      draft.discard()
    }
    const stopped = await native.stopSession(true)
    return stopped && !signal?.aborted
  }

  function leave(signal?: AbortSignal) {
    return (pendingLeave ??= prepareLeave(signal).finally(() => {
      pendingLeave = undefined
      closing = undefined
    }))
  }

  // 同一配置内切页也要保存，但不结束原生会话，不在失败时询问是否放弃。
  async function beforePageChange() {
    return !pendingLeave && !!(await startCheckpoint('leave'))?.ok && !draft.dirtyCount.value
  }

  function beforeLeave() {
    // 应用关闭准备进行中，拒绝新导航借用本次关窗结果。
    if (closing) return Promise.resolve(false)
    return leave()
  }

  let unregisterAppClose: (() => void) | undefined
  const cancelClose = () => closing?.abort()
  function registerClose() {
    unregisterAppClose = registerAppCloseGuard(() => {
      // 路由确认已打开时，撤销本次关闭可让主进程恢复窗口。
      if (pendingLeave && !closing) return Promise.resolve(false)
      closing ??= new AbortController()
      return leave(closing.signal)
    }, cancelClose)
  }
  if (getCurrentInstance()) onMounted(registerClose)
  else registerClose()
  let disposed = false
  onScopeDispose(() => {
    disposed = true
    cancelClose()
    unregisterAppClose?.()
  })

  async function startNative(operation: ConfigOperation, day?: string) {
    const selected = target.value
    const sameSession = captureSession()
    if (!nativeActions.value.includes(operation)) return false
    if (selected.mode === 'plan' ? !day : day !== undefined) return false
    if (!(await readyForAction()) || !sameSession() || !nativeActions.value.includes(operation))
      return false
    // 计划归属取自当前配置回读，面板只指定日期，不能传入任意脚本、账号或本机路径。
    if (selected.mode === 'plan') {
      const owner = currentDetail.value?.planScriptId
      if (!owner || !day || operation !== 'config') return false
      nativeStopError.value = null
      return native.startConfig(owner, 'default', operation, { id: selected.id, day })
    }
    const source = currentDetail.value?.source
    const scriptId = selected.mode === 'user' ? selected.scriptId : selected.id
    const userId = selected.mode === 'user' && source !== 'shared' ? selected.id : 'default'
    nativeStopError.value = null
    return native.startConfig(scriptId, userId, operation)
  }

  async function stopNative() {
    const selected = target.value
    nativeStopError.value = null
    if (native.currentSessionViewOnly.value) {
      const stopped = await native.stopSession(true)
      if (!stopped && native.taskId.value) {
        const errorText = t('core.plan.universal.stopFailed')
        nativeStopError.value = errorText
        message.error(errorText)
      }
    } else {
      await native.saveSession()
      if (native.taskId.value) {
        nativeStopError.value = t('core.plan.universal.saveFailed')
      }
    }
    if (isCurrent(selected) && !native.taskId.value) await detail.refetch()
  }

  function isCurrent(selected: ConfigEditorTarget) {
    const current = target.value
    return (
      current.id === selected.id &&
      current.mode === selected.mode &&
      (selected.mode !== 'plan' || (current.mode === 'plan' && current.day === selected.day)) &&
      (selected.mode !== 'user' ||
        (current.mode === 'user' && current.scriptId === selected.scriptId))
    )
  }

  // 切换目标或替换配置后，不再沿用旧会话。
  function captureSession() {
    const selected = target.value
    const uid = configUid.value
    return () => isCurrent(selected) && configUid.value === uid
  }

  const restoreApi = {
    ...backupApi,
    async restore(...args: Parameters<typeof backupApi.restore>) {
      if (exclusive.value || pendingLeave || busy.value)
        throw new Error(t('core.edit.configLocked'))
      const sameSession = captureSession()
      // 结算临时编辑，但不提交用户即将用备份替换的草稿。
      if (!(await startCheckpoint('restore'))?.ok) return
      // 从发送恢复请求到回读完成都不允许旧草稿提交。拒绝或要求二次确认时保留草稿。
      replacingDraft.value = true
      try {
        const response = await backupApi.restore(...args)
        if (response.code === 200 && sameSession()) {
          draft.discard()
          await detail.refetch()
        }
        return response
      } finally {
        replacingDraft.value = false
      }
    },
  }

  async function reload() {
    if (busy.value || exclusive.value) return
    if (!currentDetail.value) {
      const selected = target.value
      const result = await detail.refetch()
      if (result.isSuccess && isCurrent(selected)) {
        draft.reset(result.data.values, { keepDraft: false })
        configRevision.value++
      }
      return
    }
    // 已加载页面的重试只刷新基线，不能走恢复配置的草稿替换流程。
    await detail.refetch({ cancelRefetch: false })
  }

  // 校验、等待回读、实际写入都在同一队列项内。先记录失败，再放行等待队列的保存或离页。
  function enqueueCommit(run: () => Promise<PluginUiSaveResult>) {
    return saveQueue.enqueue(async () => {
      let result: PluginUiSaveResult | undefined
      try {
        result = await run()
        return result
      } finally {
        if (!result?.ok) invalidations++
      }
    })
  }

  async function submitPage(
    activation: PluginUiActivation | undefined,
    valid: () => boolean
  ): Promise<CheckpointResult> {
    saving.value = true
    try {
      if (detail.isFetching.value) await detail.refetch({ cancelRefetch: false })
      if (!valid()) return
      const fields = draft.changes.value
      if (!fields.length) return { ok: true }
      // 入队时给出不可写原因。排队期间权限或配置变化时，取消旧提交。
      const writable = () => canSave.value && !detail.isFetching.value
      if (!writable()) return readOnly()
      const revision = configRevision.value
      return await saveQueue.enqueue(async () => {
        if (!valid() || configRevision.value !== revision || !writable()) return
        return persist(activation, fields, 'page')
      })
    } finally {
      saving.value = false
    }
  }

  async function persist(
    activation: PluginUiActivation | undefined,
    fields: SettingsChange[],
    scope: 'page' | 'partial'
  ): Promise<PluginUiSaveResult> {
    const data = draft.snapshot(fields)
    const selected = target.value
    // 绑定始终成对提交。只读的不可用原因由后端根据 ID 处理。
    const payload =
      data.game && selected.mode !== 'plan'
        ? { ...data, game: { game_id: data.game.game_id, device_id: data.game.device_id } }
        : data
    const revision = configRevision.value
    const plan = selected.mode === 'plan' ? beginAnalyticsOperation('plan_edit_finished') : null
    const config =
      selected.mode !== 'plan' ? beginAnalyticsOperation('config_write_finished') : null
    let outcome: 'success' | 'failure' = 'failure'
    try {
      writing = requestApi(
        () => writeConfig(selected, payload, activation),
        t('core.plugins.saveFailed')
      )
      await writing
      writing = undefined
      outcome = 'success'
      void client.invalidateQueries({
        queryKey: selected.mode === 'plan' ? ['config', 'plans'] : ['config', 'script-list'],
      })
      if (isCurrent(selected)) {
        if (scope === 'page') saveError.value = undefined
        draft.commit(data, fields)
        awaitingReadback = true
        // 只标记本次主动发起的回读，已有请求或被替换的请求不归这次保存。
        const readback =
          activation && configRevision.value === revision && !detail.isFetching.value
            ? Symbol()
            : undefined
        nextReadback = readback
        const reading = detail.refetch({ cancelRefetch: false })
        nextReadback = undefined
        const [result] = await Promise.all([reading, archiveFor('save', selected)])
        await nextTick()
        if (
          readback &&
          result.data?.readback === readback &&
          configRevision.value === revision + 1 &&
          isCurrent(selected)
        ) {
          return { ok: true, readbackRevision: configRevision.value }
        }
      }
      return { ok: true }
    } catch (error) {
      const text = apiErrorMessage(error, t('core.plugins.saveFailed'))
      const { code, fieldErrors } = error instanceof ApiResponseError ? error : {}
      if (isCurrent(selected)) {
        draft.saveFailed(error, scope === 'partial' ? fields : undefined)
        // 字段错误随用户修正逐项清除。无字段信息的失败保留原因，直至重试或放弃。
        if (!fieldErrors || !Object.keys(fieldErrors).length) {
          saveError.value = {
            message: text,
            fields: scope === 'partial' ? new Set(fields.map(fieldKey)) : undefined,
          }
        } else if (scope === 'page') saveError.value = undefined
      }
      return {
        ok: false,
        code: code === undefined ? 'save_failed' : String(code),
        message: text,
        ...(fieldErrors && { fieldErrors }),
      }
    } finally {
      plan?.finish({
        plan_type: currentDetail.value?.planType ?? 'unknown',
        view_kind: 'complex',
        operation_kind: 'save',
        outcome,
      })
      if (selected.mode !== 'plan')
        config?.finish({
          owner_kind: selected.mode === 'setup' ? 'script' : selected.mode,
          section_kind: analyticsConfigSection(data),
          script_type: getAnalyticsScriptType(
            selected.mode === 'user' ? selected.scriptId : selected.id
          ),
          outcome,
        })
      writing = undefined
    }
  }

  async function save(activation?: PluginUiActivation, signal?: AbortSignal) {
    if (pendingLeave) return false
    return !!(await startCheckpoint('save', activation, signal))?.ok
  }

  function startCheckpoint(
    reason: CheckpointReason,
    activation?: PluginUiActivation,
    signal?: AbortSignal,
    scope: 'checkpoint' | 'leave' | 'all' = reason === 'save' ? 'checkpoint' : 'all'
  ): Promise<CheckpointResult> {
    if (replacingDraft.value) return Promise.resolve(undefined)
    const current = checkpoint.value
    if (current) {
      if (current.reason === 'restore' || reason === 'restore') return Promise.resolve(undefined)
      if (reason === 'save' || current.reason === 'leave') return current.result
      // 手动保存成功后只补跑离页守卫。失败直接留页，不触发守卫里的写入或确认。
      return current.result.then(result =>
        result?.ok ? startCheckpoint('leave', undefined, signal, 'leave') : undefined
      )
    }
    const sameSession = captureSession()
    const before = invalidations
    const panels = [...pluginLeaveGuards]
    const valid = () =>
      !disposed &&
      !signal?.aborted &&
      sameSession() &&
      before === invalidations &&
      panels.every(guard => pluginLeaveGuards.has(guard))

    const result = submit()
      .then(outcome => {
        // 失败只使此前发起的导航失效。
        if (outcome ? !outcome.ok : reason === 'save') invalidations++
        return outcome
      })
      .finally(() => {
        checkpoint.value = undefined
      })
    checkpoint.value = { reason, result }
    return result

    async function submit(): Promise<CheckpointResult> {
      // 离页和关窗还要等旧面板独立入队的游戏绑定。普通保存只等本编辑器。
      const waitForWrites =
        reason === 'leave' ? saveQueue.waitForIdle : () => until(saveQueue.isSaving).toBe(false)
      await waitForWrites()
      if (!valid() || creatingUser.value || runningKey.value) return
      // 主动取消保持静默。守卫超时或异常由捕获它的一层提示。
      if (!(await runPanelGuards(scope, signal))) return
      await nextTick()
      // 守卫结算输入时可能有新的写入入队。
      await waitForWrites()
      if (!valid()) return
      if (reason === 'restore' || (!draft.dirtyCount.value && !detail.isFetching.value))
        return { ok: true }
      const result = await submitPage(activation, valid)
      return valid() ? result : undefined
    }
  }

  async function readyForAction(activation?: PluginUiActivation, signal?: AbortSignal) {
    const cancelled = () => !!pendingLeave || disposed || signal?.aborted
    if (cancelled()) return false
    const sameSession = captureSession()
    return (
      (await save(activation, signal)) &&
      !cancelled() &&
      sameSession() &&
      canWriteNow() &&
      !draft.dirtyCount.value
    )
  }

  async function runAction(...args: Parameters<typeof executeAction>) {
    const [group, hint, owner, panel] = args
    // 路径探测等动作会替换所属输入，仍由原有确认框处理未确认的路径。
    if (!owner) {
      if (panel && !panel.canRun()) return 'cancelled' as const
      if (!(await readyForAction(panel?.activation))) return 'cancelled' as const
      const current = ui.value?.hints?.[group]?.find(item => item.field === hint.field)
      if (!current || current.editable !== true) return 'cancelled' as const
      args[1] = current
    }
    return executeAction(...args)
  }

  function pendingRead() {
    if (saving.value || !detail.isFetching.value) return undefined
    return () => detail.refetch({ cancelRefetch: false })
  }

  const readOnly = (): PluginUiSaveResult => ({
    ok: false,
    code: 'read_only',
    message: t('core.plugins.readOnly'),
  })

  // 切换通知后立即保存整页，回读渠道权限。撤销失败的开关不触发其他草稿重试。
  async function commitAccountField(group: string, field: string, panel?: PluginPanelContext) {
    if (target.value.mode !== 'user' || group !== 'notify' || field !== 'enabled') return
    if (!draft.changes.value.some(item => item.group === group && item.field === field)) return
    if (panel) await panel.checkpoint?.()
    else await save()
  }

  async function saveWheel(
    changes: PluginUiChange[],
    commit: boolean,
    activation: PluginUiActivation,
    checkpointSignal?: AbortSignal
  ): Promise<PluginUiSaveResult> {
    if (saving.value || !canEdit.value) return readOnly()
    if (commit && !checkpointSignal && !canWriteNow()) return readOnly()
    if (checkpointSignal && (pendingLeave || checkpoint.value || checkpointSignal.aborted))
      return readOnly()
    for (const { group, field, value } of changes) draft.update(group, field, value)
    if (checkpointSignal) {
      return (
        (await startCheckpoint('save', activation, checkpointSignal)) ?? {
          ok: false,
          code: 'cancelled',
          message: t('core.plugins.saveFailed'),
        }
      )
    }
    if (!commit) return { ok: true }

    // 旧面板的提交已经在队列里，只写本次指定且有改动的字段。
    saving.value = true
    try {
      const fields = draft.changes.value.filter(({ group, field }) =>
        changes.some(change => change.group === group && change.field === field)
      )
      return fields.length ? await persist(activation, fields, 'partial') : { ok: true }
    } finally {
      saving.value = false
    }
  }

  function wheelEditor(
    locked: boolean,
    resolveMount: () => WheelMount | undefined = resolveSurfaceMount,
    visibleGroups?: PluginUiEditor['groups'],
    shell?: Pick<
      PluginUiEditor,
      | 'scriptName'
      | 'scriptType'
      | 'hasBackupTargets'
      | 'nativeSessionActive'
      | 'nativeSessionLoading'
      | 'openPage'
      | 'back'
      | 'openScriptSettings'
      | 'startNativeSession'
      | 'openRestoreModal'
    >
  ): PluginUiEditor {
    const selected = target.value
    const activation = resolveMount()
    const visiblePanelGroups = visibleGroups ?? panelGroups.value
    const scopedErrors = (errors: Record<string, string>) =>
      Object.fromEntries<string>(
        visiblePanelGroups.flatMap(({ name, hints }) =>
          hints.flatMap(({ field }) => {
            const key = `${name}.${field}`
            return field && errors[key] ? [[key, errors[key]] as const] : []
          })
        )
      )
    const isActive = () => {
      const mount = resolveMount()
      return (
        !locked &&
        !context.value?.locked &&
        isCurrent(selected) &&
        !!mount &&
        mount.activationId === activation?.activationId &&
        mount.pageId === activation?.pageId
      )
    }
    return {
      locale: locale.value,
      locked: locked || !!context.value?.locked,
      busy: busy.value || detail.isError.value,
      waitForRead: pendingRead(),
      enqueueCommit,
      groups: visiblePanelGroups,
      values: draft.values,
      fieldErrors: scopedErrors(draft.errors.value),
      checkpoint: async signal =>
        isActive() && (await readyForAction(activation, signal)) && isActive(),
      configRevision: configRevision.value,
      registerBeforeLeave: guard => {
        pluginLeaveGuards.add(guard)
        return () => {
          pluginLeaveGuards.delete(guard)
        }
      },
      save: async (changes, commit, checkpointSignal) => {
        if (!activation || !isActive()) return readOnly()
        const result = await saveWheel(changes, commit, activation, checkpointSignal)
        return visibleGroups && !result.ok && result.fieldErrors
          ? { ...result, fieldErrors: scopedErrors(result.fieldErrors) }
          : result
      },
      runAction: async (group, hint, canRun) => {
        if (!activation || !isActive()) return 'cancelled'
        const owner = hint.field
          ? resolveActionOwner(visiblePanelGroups, group, hint.field)
          : undefined
        return runAction(group, hint, owner, {
          activation,
          canRun: () => isActive() && canRun(),
        })
      },
      notify: (severity, text) => {
        // 面板也会报告提交失败；保存栏已展示的原因不再重复弹出。
        if (severity === 'error' && draft.dirtyCount.value && text === saveIssue.value) return
        void message[severity](text)
      },
      ...shell,
    }
  }

  async function finishSetup(openUser: (id: string) => void, activation?: PluginUiActivation) {
    const selected = target.value
    if (selected.mode !== 'setup' || !canSubmit.value) return
    if (!(await readyForAction(activation)) || !isCurrent(selected) || !canSubmit.value) return
    creatingUser.value = true
    try {
      const user = await addUser(selected.id, { firstOnly: true })
      if (user?.userId && isCurrent(selected)) openUser(user.userId)
    } finally {
      creatingUser.value = false
    }
  }

  return {
    linkedPlanId: computed(() => currentDetail.value?.linkedPlanId),
    draft,
    gameBinding,
    ui,
    context,
    hasWebhooks: computed(() => currentDetail.value?.hasWebhooks),
    configUid,
    groups,
    surface,
    wheel,
    extraPages,
    resolveSubPageMount,
    wheelTarget,
    refreshWheel,
    wheelEditor,
    tables,
    saving,
    saveError: saveIssue,
    saveControlsDisabled: computed(
      () => exclusive.value || busy.value || configLocked.value || !!context.value?.locked
    ),
    exclusive,
    canSave,
    canSubmit,
    creatingUser,
    optionsInvalid,
    blockOptions,
    finishSetup,
    backupTargets,
    restoreApi,
    native,
    nativeStopError,
    nativeActions,
    startNative,
    stopNative,
    busy,
    loading: computed(() => !currentDetail.value && detail.isFetching.value),
    error: computed(
      () =>
        detail.error.value &&
        apiErrorMessage(detail.error.value, t('core.plugins.settingsLoadFailed'))
    ),
    activeFields,
    runningKey,
    runAction,
    beforeLeave,
    commitAccountField,
    get invalidations() {
      return invalidations
    },
    beforePageChange,
    reload,
    save,
  }
}
