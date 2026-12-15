import {
  computed,
  getCurrentInstance,
  nextTick,
  onMounted,
  onScopeDispose,
  ref,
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
  type PluginUiChange,
  type PluginUiEditor,
  type PluginUiSaveResult,
  type PluginUiTarget,
  type WheelMount,
} from '@/host/usePluginUiRuntime'
import {
  settingsChanges,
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
  const committedFields = new Map<string, PluginUiChange>()
  const settings = usePluginSettingsDraft()
  const draft = {
    ...settings,
    discardField(group: string, field: string) {
      committedFields.delete(`${group}.${field}`)
      settings.discardField(group, field)
    },
  }
  const pendingSave = ref<{
    target: ConfigEditorTarget
    fields?: SettingsChange[]
    acknowledged: boolean
    readback?: symbol
  }>()
  const replacingDraft = ref(0)
  const saving = computed(() => !!pendingSave.value)
  const autoSaveQueue = useSaveQueue()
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
  const { restoreApi, ensureBackup } = useConfigBackupApi({
    scriptId: () => (target.value.mode === 'user' ? target.value.scriptId : target.value.id),
    userId: () => (target.value.mode === 'user' ? target.value.id : null),
    logger: window.electronAPI.getLogger('配置归档'),
  })
  let nextReadback: symbol | undefined
  const detail = useConfigQuery({
    queryKey: computed(() => ['declarative-config', target.value]),
    queryFn: async ({ queryKey }) => {
      const selected = queryKey[1] as ConfigEditorTarget
      const readback = nextReadback
      nextReadback = undefined
      const { data, editor, uiSources, index } = await requestApi(
        () => readConfig(selected),
        t('core.plugins.settingsLoadFailed')
      )
      const document = data[selected.id]
      if (!document) throw new Error(t('core.apiErrors.invalidResponse'))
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
        values: declarativeValues(declarativeGroups(document.ui), document),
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
  const draftReset = ref(0)
  watch([configUid, draftReset], () => committedFields.clear(), { flush: 'sync' })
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
  const { activeFields, runningKey, runAction } = useDeclarativeActions(
    configUid,
    computed(() => saving.value || detail.isFetching.value),
    () => detail.refetch(),
    draft
  )
  const operationBusy = computed(
    () =>
      creatingUser.value ||
      replacingDraft.value > 0 ||
      runningKey.value !== null ||
      native.configLoading.value ||
      !!native.taskId.value ||
      native.stopping.value
  )
  const busy = computed(() => saving.value || operationBusy.value)
  // 已有当前配置时，字段写入和后台回读保持表单可编辑；主动恢复仍独占草稿。
  const formBusy = computed(() => {
    if (!currentDetail.value) return true
    const pending = pendingSave.value
    return (
      operationBusy.value ||
      detail.isError.value ||
      !!(pending && (!pending.fields || !isCurrent(pending.target)))
    )
  })
  const canWrite = computed(
    () =>
      !!configUid.value &&
      !context.value?.locked &&
      !busy.value &&
      !detail.isFetching.value &&
      !detail.isError.value &&
      !activeFields.value.length
  )
  function isEditable({ group, field }: SettingsChange) {
    return ui.value?.hints?.[group]?.some(hint => hint.field === field && hint.editable !== false)
  }
  const canSubmit = computed(
    () =>
      canWrite.value &&
      !(context.value?.blocks != null ? blockOptions.optionsInvalid.value : optionsInvalid.value) &&
      draft.changes.value.every(isEditable)
  )
  const canSave = computed(() => canSubmit.value && draft.dirtyCount.value > 0)

  const configRevision = ref(0)
  // 每个区块共用这份记录。只让外部改动过的字段作废，前一笔保存的回读不拦截后一笔。
  const externalRevisions = new Map<string, number>()
  let resetRevision = 0
  const fieldRevision = (group: string, field: string) =>
    externalRevisions.get(`${group}.${field}`) ?? resetRevision
  // 锁、触发器和其它窗口都可能引起回读。仅在同一条目内保留未提交的字段。
  watch(
    [detail.data, detail.dataUpdatedAt],
    ([next], previous) => {
      const last = previous?.[0]
      if (next !== last) {
        const keepDraft =
          !!next?.editor &&
          next.editor.configUid === last?.editor?.configUid &&
          isCurrent(last.selected)
        const pending = pendingSave.value
        if (!keepDraft) {
          externalRevisions.clear()
          resetRevision = configRevision.value + 1
        } else {
          const own =
            next.readback && next.readback === pending?.readback ? pending.fields : undefined
          for (const { group, field } of settingsChanges(next.values, last.values)) {
            if (own?.some(item => item.group === group && item.field === field)) continue
            externalRevisions.set(`${group}.${field}`, configRevision.value + 1)
          }
        }
        draft.reset(next?.values ?? {}, {
          pendingFields: pending?.acknowledged ? undefined : pending?.fields,
          keepDraft,
        })
      }
      configRevision.value++
    },
    { immediate: true }
  )

  function confirmDiscard(signal?: AbortSignal) {
    return (
      !draft.dirtyCount.value ||
      confirm({
        ...(signal && { signal }),
        title: t('core.edit.youHaveUnsavedChanges'),
        okText: t('core.edit.discardChanges'),
        cancelText: t('core.edit.keepEditing'),
        tone: 'danger',
      })
    )
  }

  const pluginLeaveGuards = new Set<(deadline?: number, signal?: AbortSignal) => Promise<boolean>>()
  let pendingLeave: Promise<boolean> | undefined
  let closing: AbortController | undefined

  async function prepareLeave(signal?: AbortSignal) {
    const blocked = () => signal?.aborted || saving.value || creatingUser.value || runningKey.value
    await autoSaveQueue.waitForIdle()
    if (blocked()) return false

    const deadline = Date.now() + PLUGIN_BEFORE_LEAVE_TIMEOUT_MS
    for (const guard of [...pluginLeaveGuards]) {
      if (signal?.aborted) return false
      if (!pluginLeaveGuards.has(guard)) continue
      if (Date.now() >= deadline) {
        console.error('[useDeclarativeConfigEditor] 插件离页守卫总耗时超时，已放行')
        break
      }
      try {
        if ((await guard(deadline, signal)) === false) return false
      } catch (error) {
        console.error('[useDeclarativeConfigEditor] 插件离页守卫失败:', error)
      }
    }

    await autoSaveQueue.waitForIdle()
    if (blocked()) return false
    if (signal && draft.dirtyCount.value > 0) await window.electronAPI?.windowFocus?.()
    if (signal?.aborted || !(await confirmDiscard(signal)) || signal?.aborted) return false
    const stopped = await native.stopSession(true)
    return stopped && !signal?.aborted
  }

  function leave(signal?: AbortSignal) {
    return (pendingLeave ??= prepareLeave(signal).finally(() => {
      pendingLeave = undefined
      closing = undefined
    }))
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
  onScopeDispose(() => {
    cancelClose()
    unregisterAppClose?.()
  })

  async function startNative(operation: ConfigOperation) {
    const selected = target.value
    if (!canWrite.value || !nativeActions.value.includes(operation) || selected.mode === 'plan')
      return false
    // 按已回读的配置启动，来源保存失败或仍在草稿中时不能打开另一份配置。
    const source = currentDetail.value?.source
    if (
      selected.mode === 'user' &&
      draft.changes.value.some(c => c.group === 'info' && c.field === 'mode')
    )
      return false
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

  async function readBack(selected: ConfigEditorTarget, uid?: string) {
    if (!isCurrent(selected) || (uid && configUid.value !== uid)) return
    replacingDraft.value++
    try {
      const result = await detail.refetch()
      if (
        result.isSuccess &&
        isCurrent(selected) &&
        (!uid || uid === result.data.editor?.configUid)
      ) {
        draft.reset(result.data.values, { keepDraft: false })
        draftReset.value++
        externalRevisions.clear()
        resetRevision = ++configRevision.value
      }
    } finally {
      replacingDraft.value--
    }
  }

  // 恢复确认打开时固定配置身份，旧弹窗不能回读新条目。
  const onRestored = computed(() => {
    const selected = target.value
    const uid = configUid.value
    return () => readBack(selected, uid)
  })

  async function reload() {
    const selected = target.value
    if (!busy.value && (await confirmDiscard()) && isCurrent(selected)) await readBack(selected)
  }

  async function persist(
    activation?: PluginUiActivation,
    fields?: SettingsChange[],
    options?: { silent?: boolean; submitted?: SettingsValues }
  ): Promise<PluginUiSaveResult> {
    const selected = target.value
    const revision = configRevision.value
    const submitted = options?.submitted ?? draft.snapshot()
    const data = draft.patch(submitted, fields)
    pendingSave.value = { target: selected, fields, acknowledged: false }
    const plan = selected.mode === 'plan' ? beginAnalyticsOperation('plan_edit_finished') : null
    const config =
      selected.mode !== 'plan' ? beginAnalyticsOperation('config_write_finished') : null
    let outcome: 'success' | 'failure' = 'failure'
    try {
      await requestApi(() => writeConfig(selected, data, activation), t('core.plugins.saveFailed'))
      outcome = 'success'
      void client.invalidateQueries({
        queryKey: selected.mode === 'plan' ? ['config', 'plans'] : ['config', 'script-list'],
      })
      if (isCurrent(selected)) {
        pendingSave.value.acknowledged = true
        draft.commit(submitted, fields)
        // 逐步编辑时每个字段都弹一次成功提示会很吵，自动保存保持静默，只在失败时提示
        if (!options?.silent) message.success(t('core.plugins.saved'))
        // 只标记本次主动发起的回读，已有请求或被替换的请求不归这次保存。
        const readback =
          fields && configRevision.value === revision && !detail.isFetching.value
            ? Symbol()
            : undefined
        pendingSave.value.readback = readback
        nextReadback = readback
        const reading = detail.refetch()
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
      if (isCurrent(selected)) {
        draft.saveFailed(error)
        if (!activation) message.error(text)
      }
      const code = error instanceof ApiResponseError ? error.code : undefined
      const fieldErrors = error instanceof ApiResponseError ? error.fieldErrors : undefined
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
      pendingSave.value = undefined
    }
  }

  async function save(activation?: PluginUiActivation) {
    return canSave.value && (await persist(activation)).ok
  }

  function pendingRead() {
    if (busy.value || !detail.isFetching.value) return undefined
    return () => detail.refetch({ cancelRefetch: false })
  }

  function commitField(group: string, field: string) {
    const selected = target.value
    const key = `${group}.${field}`
    const value = draft.snapshotField(group, field)
    const reset = draftReset.value
    const uid = configUid.value
    if (
      !saving.value &&
      !autoSaveQueue.isSaving.value &&
      !draft.differsFromBaseline(group, field, value)
    ) {
      committedFields.delete(key)
      return
    }
    void autoSaveQueue.enqueue(async () => {
      await nextTick()
      const read = pendingRead()
      if (read) await read()
      if (!isCurrent(selected) || configUid.value !== uid || draftReset.value !== reset) return
      // 前一次保存可能改变基线。只提交失焦时确认的值，后续键入保留为草稿。
      committedFields.set(key, { group, field, value })
      if (!canSubmit.value) return
      const submitted: SettingsValues = {}
      const fields: SettingsChange[] = []
      // 联动选项修正后，连同此前等待校验通过的字段一起提交。
      for (const [fieldKey, entry] of committedFields) {
        if (
          !isEditable(entry) ||
          !draft.differsFromBaseline(entry.group, entry.field, entry.value)
        ) {
          committedFields.delete(fieldKey)
          continue
        }
        fields.push({ group: entry.group, field: entry.field })
        const groupValues = (submitted[entry.group] ??= {})
        groupValues[entry.field] = entry.value
      }
      if (!fields.length) return
      const result = await persist(undefined, fields, { silent: true, submitted })
      if (result.ok && isCurrent(selected)) committedFields.clear()
    }, `${configUid.value}.${key}`)
  }

  const readOnly = (): PluginUiSaveResult => ({
    ok: false,
    code: 'read_only',
    message: t('core.plugins.saveFailed'),
  })

  async function saveWheel(
    changes: PluginUiChange[],
    commit: boolean,
    activation: PluginUiActivation
  ): Promise<PluginUiSaveResult> {
    if (!canWrite.value) return readOnly()
    for (const { group, field, value } of changes) draft.update(group, field, value)
    if (!commit) return { ok: true }
    const fields = draft.changes.value.filter(({ group, field }) =>
      changes.some(change => change.group === group && change.field === field)
    )
    return fields.length ? persist(activation, fields, { silent: true }) : { ok: true }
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
      busy: busy.value || detail.isFetching.value || detail.isError.value,
      formBusy: formBusy.value,
      draftReset: draftReset.value,
      fieldRevision,
      discardField: draft.discardField,
      waitForRead: pendingRead(),
      groups: visiblePanelGroups,
      values: draft.values,
      ...(visibleGroups && { fieldErrors: scopedErrors(draft.errors.value) }),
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
      runAction: async (group, hint, value, canRun) => {
        if (!activation || !isActive()) return 'cancelled'
        const owner = hint.field
          ? resolveActionOwner(visiblePanelGroups, group, hint.field)
          : undefined
        return runAction(group, hint, value, owner, {
          activation,
          canRun: () => isActive() && canRun(),
        })
      },
      notify: (severity, text) => void message[severity](text),
      ...shell,
    }
  }

  async function finishSetup(openUser: (id: string) => void, activation?: PluginUiActivation) {
    const selected = target.value
    if (selected.mode !== 'setup' || !canSubmit.value) return
    if (draft.dirtyCount.value && !(await save(activation))) return
    if (!isCurrent(selected) || !canSubmit.value) return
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
    canSave,
    canSubmit,
    creatingUser,
    optionsInvalid,
    blockOptions,
    finishSetup,
    backupTargets,
    restoreApi,
    onRestored,
    native,
    nativeStopError,
    nativeActions,
    startNative,
    stopNative,
    formBusy,
    busy: computed(() => busy.value || detail.isFetching.value),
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
    commitField,
    reload,
    save,
  }
}
