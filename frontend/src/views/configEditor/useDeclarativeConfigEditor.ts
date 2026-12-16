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
  sameValue,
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
  type CheckpointResult = 'ok' | 'cancelled' | 'failed'
  type CheckpointReason = 'save' | 'leave' | 'restore'
  const checkpoint = shallowRef<{ reason: CheckpointReason; result: Promise<CheckpointResult> }>()
  const saveQueue = useSaveQueue()
  const saving = ref(false)
  // 入队即拦截交互，只有本编辑器的排队请求参与判定。冻结前允许控件完成已开始的异步编辑。
  const phase = computed(() => {
    if (saving.value) return 'frozen'
    return checkpoint.value || saveQueue.isSaving.value ? 'preparing' : 'idle'
  })
  const exclusive = computed(() => phase.value !== 'idle')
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
    if (mode !== 'user' && !(mode === 'script' && sharedConfig?.value)) return []
    return currentDetail.value?.operations ?? []
  })
  const context = computed(() => currentDetail.value?.editor)
  const configUid = computed(() => context.value?.configUid ?? '')
  watch([configUid, draft.changes], ([uid, changes], [previous]) => {
    if (!saveError.value) return
    // 局部提交被撤销或已重试成功时，不能把失败状态留给无关草稿。
    const { fields } = saveError.value
    if (
      uid !== previous ||
      !changes.length ||
      (fields && !changes.some(({ group, field }) => fields.has(group + '.' + field)))
    ) {
      saveError.value = undefined
    }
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
  const canWrite = computed(() => canRequestSave.value && !detail.isFetching.value)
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
    if (result === 'cancelled') return false
    if (signal && (draft.dirtyCount.value > 0 || before !== invalidations))
      await window.electronAPI?.windowFocus?.()
    // 本次离页自己写失败时，仍允许用户确认放弃。此前已开始的保存失败则留页。
    if ((before !== invalidations && result !== 'failed') || signal?.aborted) return false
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
    return !pendingLeave && (await startCheckpoint('leave')) === 'ok' && !draft.dirtyCount.value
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

  async function startNative(operation: ConfigOperation) {
    const selected = target.value
    if (selected.mode === 'plan' || !nativeActions.value.includes(operation)) return false
    if (!(await readyForAction()) || !nativeActions.value.includes(operation)) return false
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

  const restoreApi = {
    ...backupApi,
    async restore(...args: Parameters<typeof backupApi.restore>) {
      if (exclusive.value || pendingLeave || busy.value)
        throw new Error(t('core.edit.configLocked'))
      const selected = target.value
      const uid = configUid.value
      // 结算临时编辑，但不提交用户即将用备份替换的草稿。
      if ((await startCheckpoint('restore')) !== 'ok') return
      // 从发送恢复请求到回读完成都不允许旧草稿提交。拒绝或要求二次确认时保留草稿。
      replacingDraft.value = true
      try {
        const response = await backupApi.restore(...args)
        if (response.code === 200 && isCurrent(selected) && configUid.value === uid) {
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

  type Submission =
    | { kind: 'commit'; activation?: PluginUiActivation; changes: PluginUiChange[] }
    | { kind: 'checkpoint'; activation?: PluginUiActivation; valid: () => boolean }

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

  // 两种提交共用一次冻结、写入和回读。显式提交已在面板写队列中，不能再等待或进入同一队列。
  async function submitFields(request: Submission): Promise<PluginUiSaveResult | undefined> {
    try {
      if (request.kind === 'commit') {
        for (const { group, field, value } of request.changes) draft.update(group, field, value)
      }
      saving.value = true
      if (request.kind === 'checkpoint') {
        if (detail.isFetching.value) await detail.refetch({ cancelRefetch: false })
        if (!request.valid()) return
      }
      const fields =
        request.kind === 'checkpoint'
          ? draft.changes.value
          : draft.changes.value.filter(({ group, field }) =>
              request.changes.some(change => change.group === group && change.field === field)
            )
      if (!fields.length) return { ok: true }
      if (request.kind === 'commit') return await persist(request, fields)
      if (!canWrite.value || !canSubmit.value) return readOnly()
      const revision = configRevision.value
      return await saveQueue.enqueue(async () => {
        if (
          !request.valid() ||
          configRevision.value !== revision ||
          !canWrite.value ||
          !canSave.value
        )
          return
        return persist(request, fields)
      })
    } finally {
      saving.value = false
    }
  }

  async function persist(
    request: Submission,
    fields: SettingsChange[]
  ): Promise<PluginUiSaveResult> {
    const { activation } = request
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
        if (request.kind === 'checkpoint') saveError.value = undefined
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
      const fieldErrors = error instanceof ApiResponseError ? error.fieldErrors : undefined
      if (isCurrent(selected)) {
        draft.saveFailed(error, request.kind === 'commit' ? fields : undefined)
        // 字段错误随用户修正逐项清除。无字段信息的失败保留原因，直至重试或放弃。
        if (!fieldErrors || !Object.keys(fieldErrors).length) {
          saveError.value = {
            message: text,
            fields:
              request.kind === 'commit'
                ? new Set(fields.map(({ group, field }) => group + '.' + field))
                : undefined,
          }
        } else if (request.kind === 'checkpoint') saveError.value = undefined
      }
      const code = error instanceof ApiResponseError ? error.code : undefined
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
    return (await startCheckpoint('save', activation, signal)) === 'ok'
  }

  function startCheckpoint(
    reason: CheckpointReason,
    activation?: PluginUiActivation,
    signal?: AbortSignal,
    submitted?: CheckpointResult
  ): Promise<CheckpointResult> {
    if (replacingDraft.value) return Promise.resolve('cancelled')
    const current = checkpoint.value
    if (current) {
      if (current.reason === 'restore' || reason === 'restore') return Promise.resolve('cancelled')
      if (reason === 'save' || current.reason === 'leave') return current.result
      // 手动保存没有执行离页专属守卫。补跑守卫并沿用原提交结果，失败不重发。
      return current.result.then(result =>
        result === 'cancelled' ? result : startCheckpoint('leave', undefined, signal, result)
      )
    }
    const selected = target.value
    const uid = configUid.value
    const before = invalidations
    const panels = [...pluginLeaveGuards]
    const valid = () =>
      !disposed &&
      !signal?.aborted &&
      isCurrent(selected) &&
      uid === configUid.value &&
      before === invalidations &&
      panels.every(guard => pluginLeaveGuards.has(guard))

    const result = submit()
      .then(outcome => {
        // 失败只使此前发起的导航失效。复用手动保存的结果时不再重复计数。
        if (!submitted && (outcome === 'failed' || (reason === 'save' && outcome === 'cancelled')))
          invalidations++
        return outcome
      })
      .finally(() => {
        checkpoint.value = undefined
      })
    checkpoint.value = { reason, result }
    return result

    async function submit(): Promise<CheckpointResult> {
      await saveQueue.waitForIdle()
      if (!valid() || creatingUser.value || runningKey.value) return 'cancelled'
      const scope = submitted ? 'leave' : reason === 'save' ? 'checkpoint' : 'all'
      // 主动取消保持静默。守卫超时或异常由捕获它的一层提示。
      if (!(await runPanelGuards(scope, signal))) return 'cancelled'
      await nextTick()
      // 异步守卫执行期间，面板先前发起的显式提交可能刚进入写入阶段。
      if (saveQueue.isSaving.value) await saveQueue.waitForIdle()
      if (!valid()) return 'cancelled'
      // 手动保存失败不可自动重试。成功后离页守卫写入的新草稿仍需单独提交。
      if (submitted && submitted !== 'ok') return 'cancelled'
      if (reason === 'restore') return 'ok'
      if (!draft.dirtyCount.value && !detail.isFetching.value) return 'ok'
      const result = await submitFields({ kind: 'checkpoint', activation, valid })
      if (!result || !valid()) return 'cancelled'
      return result.ok ? 'ok' : 'failed'
    }
  }

  async function readyForAction(activation?: PluginUiActivation, signal?: AbortSignal) {
    if (pendingLeave || disposed || signal?.aborted) return false
    const selected = target.value
    const uid = configUid.value
    return (
      (await save(activation, signal)) &&
      !pendingLeave &&
      !disposed &&
      !signal?.aborted &&
      isCurrent(selected) &&
      uid === configUid.value &&
      canWrite.value &&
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

  // 账号通知渠道的可编辑性由后端决定。开启只交开关，关闭前一并保存
  // 即将被禁用的通知草稿，不影响账号名、任务等其他分组。
  async function commitAccountField(group: string, field: string, panel?: PluginPanelContext) {
    if (target.value.mode !== 'user' || group !== 'notify' || field !== 'enabled') return
    const enabled = draft.values.notify?.enabled
    const changes = draft.changes.value
      .filter(item => item.group === group && (item.field === field || enabled === false))
      .map(item => ({ ...item, value: draft.values[group]![item.field] }))
    if (!changes.some(item => item.field === field)) return
    if (panel) {
      // 插件复用宿主区块时仍通过面板提交，保留挂载校验。
      const result = await panel.saveConfig(changes, 'commit')
      if (!result.ok && !result.fieldErrors) panel.notify('error', result.message)
      return
    }
    const selected = target.value
    const result = await enqueueCommit(async () => {
      if (detail.isFetching.value) await detail.refetch({ cancelRefetch: false })
      if (
        disposed ||
        !isCurrent(selected) ||
        changes.some(
          ({ group, field, value }) => !sameValue(draft.values[group]?.[field], value)
        ) ||
        !canWrite.value ||
        !changes.every(fieldEditable)
      )
        return readOnly()
      return (await submitFields({ kind: 'commit', changes })) ?? readOnly()
    })
    if (!result.ok && isCurrent(selected) && !saveIssue.value && !result.fieldErrors)
      message.error(result.message)
  }

  async function saveWheel(
    changes: PluginUiChange[],
    commit: boolean,
    activation: PluginUiActivation
  ): Promise<PluginUiSaveResult> {
    if (saving.value || (commit ? !canWrite.value : !canEdit.value)) return readOnly()
    if (commit) return (await submitFields({ kind: 'commit', activation, changes })) ?? readOnly()
    for (const { group, field, value } of changes) draft.update(group, field, value)
    return { ok: true }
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
      save: async (changes, commit) => {
        if (!activation || !isActive()) return readOnly()
        const result = await saveWheel(changes, commit, activation)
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
