import { computed, getCurrentScope, onScopeDispose, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import type { PluginCatalogDocument } from '@/api'
import { OperationResultError, usePluginApi } from '@/composables/usePluginApi'
import { apiErrorMessage } from '@/utils/apiResult'
import { marketPluginIconSrc } from '@/utils/pluginIcon'
import { pluginActionHint } from './configActions'
import {
  isInstallPhaseActive,
  resolvePluginIcon,
  type InstallPhase,
  type PluginIcon,
} from './pluginCenterModel'
import type { PluginOperationLock } from './pluginOperationLock'
import { removePluginDownloadTask, upsertPluginDownloadTask } from './pluginDownloadCenter'
import type {
  OnlinePluginPreview,
  PluginConflictReport,
} from '../../../electron/services/runtime/pluginConflictReport'

export interface InstallTask {
  /** 市场条目 uid，也是安装命令的目标。 */
  uid: string
  pluginId: string | null
  upgrade: boolean
  phase: InstallPhase
  /** 安装运行中的真实步骤（后端下发），没有时界面回落为阶段文案。 */
  detail?: string | null
  /** 已请求取消，正在等待后端停止下载/安装进程。 */
  cancelling?: boolean
  /** 「全部更新」批量排队的条目由批处理统一调度，不能单独取消。 */
  batch?: boolean
}

export interface InstallSequenceResult {
  succeeded: string[]
  failed: string[]
  /** 没有执行的条目：前一项失败、所属页面已释放，或执行前按最新目录判断已无更新、不可安装。 */
  skipped: string[]
}

/** 全局下载入口展示所需的插件信息，随任务一起镜像到下载中心。 */
export interface PluginInstallMeta {
  name: string
  icon: PluginIcon
  version: string | null
  installedVersion: string | null
}

const installable = (row: PluginCatalogDocument) =>
  pluginActionHint(row.ui, 'info', 'install')?.editable === true

/** 命令结果是被取消（而不是失败）：按结构判断，避免测试替身必须构造具体错误类。 */
const isCancelledOutcome = (error: unknown) =>
  typeof error === 'object' &&
  error !== null &&
  (error as { outcome?: unknown }).outcome === 'cancelled'

/**
 * 安装与升级的状态源：对外给出「哪个插件、处于哪个阶段」，由市场卡片和更新列表就地显示。
 * 跨重启流程仍由 usePluginApi.runCommand 负责；调用方组件释放后轮询停止，后台安装继续由宿主持有，
 * 再次进入时 runCommand 会接上等待重启的候选。
 */
export function usePluginInstallation(
  lock: PluginOperationLock,
  options: {
    onInstalled?: () => Promise<unknown>
    /** 后端仍在执行的安装，离页后重新打开插件中心时也会显示。 */
    activeInstalls?: () => readonly string[]
    /**
     * 按 uid 取当前最新的市场条目；「全部更新」每项执行前用它重新判断。
     * 返回空表示条目已不在目录里。不传时沿用调用时给的条目。
     */
    latest?: (uid: string) => PluginCatalogDocument | null | undefined
    /** 按 uid 取市场视图里的名称、图标与版本，用于全局下载入口展示。 */
    meta?: (uid: string) => PluginInstallMeta | null | undefined
  } = {}
) {
  const api = usePluginApi()
  const { t, te } = useI18n()
  const installCancelledMessage = () =>
    te('core.plugins.installCancelled')
      ? t('core.plugins.installCancelled')
      : t('core.plugins.actionCancelled')
  const tasks = ref<Record<string, InstallTask>>({})
  const metaByUid = new Map<string, PluginInstallMeta>()
  const cancellingExternal = ref<Set<string>>(new Set())
  const conflictFailure = ref<{
    uid: string
    report: PluginConflictReport
    preview?: OnlinePluginPreview
  }>()
  const previewBusy = ref(false)
  const canRetryPreview = computed(() => {
    const preview = conflictFailure.value?.preview
    return !!preview && !('availability' in preview)
  })
  /** 当前是否正由逐项安装队列持有全局锁（此时其它市场卡片仍可点安装进入排队）。 */
  const queueActive = ref(false)
  /** 逐项安装队列按点击顺序执行；后端插件环境共用，真正提交仍须串行。 */
  let queue: Array<{ row: PluginCatalogDocument; settle: (succeeded: boolean) => void }> = []
  let worker: Promise<void> | null = null
  /** 本地已进入运行态但可能仍在预检，尚未提交后端安装触发器。 */
  const submitted = new Set<string>()
  const cancelRequested = new Set<string>()
  // 所属页面释放后 usePluginApi 不再跟踪命令：此后提交的安装会在后台开始却没人收尾。
  let disposed = false
  if (getCurrentScope())
    onScopeDispose(() => {
      disposed = true
      closeConflict()
      // 离页后把本地任务交给全局下载入口按后端在途安装重新接回，避免停在旧阶段。
      for (const task of Object.values(tasks.value)) {
        if (isInstallPhaseActive(task.phase)) removePluginDownloadTask(task.uid)
      }
      for (const rest of queue) rest.settle(false)
      queue = []
      worker = null
      queueActive.value = false
    })

  watch(
    () => options.activeInstalls?.() ?? [],
    active => {
      if (!cancellingExternal.value.size) return
      const visible = new Set(active)
      const next = new Set([...cancellingExternal.value].filter(uid => visible.has(uid)))
      if (next.size !== cancellingExternal.value.size) cancellingExternal.value = next
    }
  )

  function closeConflict() {
    if ((conflictFailure.value || previewBusy.value) && typeof window !== 'undefined')
      void window.electronAPI?.pluginPreviewCancel?.().catch(() => {})
    conflictFailure.value = undefined
  }

  async function requestPreview(invoke: () => Promise<OnlinePluginPreview>) {
    const current = conflictFailure.value
    if (!current || previewBusy.value) return
    previewBusy.value = true
    try {
      const preview = await invoke()
      if (conflictFailure.value !== current || disposed) return
      const report =
        'report' in preview && preview.report
          ? preview.report
          : { ...current.report, operationId: preview.operationId }
      conflictFailure.value = { ...current, report, preview }
    } catch (error) {
      if (conflictFailure.value === current && !disposed)
        message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
    } finally {
      previewBusy.value = false
    }
  }

  const rememberRow = (row: PluginCatalogDocument) => {
    const known = options.meta?.(row.uid)
    if (known) {
      metaByUid.set(row.uid, known)
      return
    }
    const info = row.info ?? {}
    const pluginId = info.plugin_name ?? null
    const textKey = pluginId ? `plugins.${pluginId}.display_name` : null
    const displayName =
      (textKey && te(textKey) ? t(textKey) : null) ?? info.display_name ?? pluginId ?? null
    const icon = resolvePluginIcon({
      uid: row.uid,
      pluginId,
      displayName,
      core: false,
      appIcon: '',
      imageSrc: marketPluginIconSrc(info.icon_png),
    })
    metaByUid.set(row.uid, {
      name: displayName ?? row.uid,
      icon,
      version: info.version ?? null,
      installedVersion: info.installed_version ?? null,
    })
  }

  const update = (task: InstallTask) => {
    tasks.value = { ...tasks.value, [task.uid]: task }
    if (!isInstallPhaseActive(task.phase)) {
      removePluginDownloadTask(task.uid)
      return
    }
    const meta = metaByUid.get(task.uid)
    upsertPluginDownloadTask({
      uid: task.uid,
      pluginId: task.pluginId,
      name: meta?.name ?? task.pluginId ?? task.uid,
      icon: meta?.icon ?? { kind: 'generic', tone: 'neutral' },
      upgrade: task.upgrade,
      version: meta?.version ?? null,
      installedVersion: meta?.installedVersion ?? null,
      phase: task.phase,
      detail: task.detail ?? null,
      cancelling: task.cancelling === true,
      batch: task.batch === true,
      cancel: () => cancel(task.uid),
    })
  }
  const drop = (uids: readonly string[]) => {
    const next = { ...tasks.value }
    for (const uid of uids) {
      delete next[uid]
      removePluginDownloadTask(uid)
    }
    tasks.value = next
  }

  const runOne = async (row: PluginCatalogDocument): Promise<boolean> => {
    rememberRow(row)
    // 以市场配置 UID 提交原安装触发器，安装与升级均等待完整加载结果后反馈。
    const task: InstallTask = {
      uid: row.uid,
      pluginId: row.info?.plugin_name ?? null,
      upgrade: row.info?.update_available === true,
      phase: 'running',
      detail: null,
      cancelling: false,
    }
    submitted.delete(row.uid)
    cancelRequested.delete(row.uid)
    closeConflict()
    update(task)
    const snapshot = () => tasks.value[task.uid] ?? task
    let preview: OnlinePluginPreview | undefined
    try {
      const { plugin_name, package_name, version } = row.info ?? {}
      const desktop = typeof window === 'undefined' ? undefined : window.electronAPI
      if (plugin_name && package_name && version && desktop?.pluginPreviewOpen) {
        previewBusy.value = true
        try {
          preview = await desktop.pluginPreviewOpen({
            pluginName: plugin_name,
            packageName: package_name,
            version,
          })
        } finally {
          previewBusy.value = false
        }
        if (disposed) return false
        if (cancelRequested.has(row.uid)) return false
        if ('report' in preview && preview.report) {
          conflictFailure.value = { uid: row.uid, report: preview.report, preview }
          update({ ...snapshot(), phase: 'failed', detail: null, cancelling: false })
          return false
        }
        await desktop.pluginPreviewCancel?.()
        if (disposed) return false
        if (cancelRequested.has(row.uid)) return false
      }
      submitted.add(row.uid)
      try {
        await api.runCommand(
          'install',
          row.uid,
          (stage, detail) => {
            const current = snapshot()
            if (stage === 'cancelling') {
              update({ ...current, cancelling: true })
              return
            }
            update({
              ...current,
              phase: stage,
              detail: stage === 'running' ? (detail ?? null) : null,
              cancelling: stage === 'running' ? current.cancelling : false,
            })
          },
          { cancelRequested: () => cancelRequested.has(row.uid) }
        )
      } finally {
        submitted.delete(row.uid)
      }
      cancelRequested.delete(row.uid)
      update({ ...snapshot(), phase: 'succeeded', detail: null, cancelling: false })
      if (!disposed)
        message.success(t(task.upgrade ? 'core.plugins.upgraded' : 'core.plugins.installed'))
      return true
    } catch (error) {
      cancelRequested.delete(row.uid)
      if (isCancelledOutcome(error)) {
        update({ ...snapshot(), phase: 'cancelled', detail: null, cancelling: false })
        if (!disposed) message.info(installCancelledMessage())
        return false
      }
      update({ ...snapshot(), phase: 'failed', detail: null, cancelling: false })
      if (error instanceof OperationResultError && error.conflictReport) {
        conflictFailure.value = {
          uid: row.uid,
          report: error.conflictReport,
          preview: preview && 'availability' in preview ? preview : undefined,
        }
      } else if (!disposed) {
        message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
      }
      return false
    }
  }

  /** 请求取消排队或正在下载/安装的插件：排队项直接移出队列，运行中的向后端写 false 打断进程树。 */
  const cancel = async (uid: string): Promise<boolean> => {
    const localTask = tasks.value[uid]
    const current = localTask ?? visibleTasks.value[uid]
    if (!current) return false
    if (current.phase === 'queued') {
      if (current.batch) return false
      const index = queue.findIndex(item => item.row.uid === uid)
      if (index < 0) return false
      const [item] = queue.splice(index, 1)
      item?.settle(false)
      update({ ...current, phase: 'cancelled', detail: null, cancelling: false })
      message.info(installCancelledMessage())
      return true
    }
    if (current.phase !== 'running' || current.cancelling) return false
    if (!localTask || !submitted.has(uid)) {
      if (localTask) {
        // 预检阶段尚未提交后端安装触发器，直接标记取消，预览返回后不再提交。
        cancelRequested.add(uid)
        update({ ...current, phase: 'cancelled', detail: null, cancelling: false })
        message.info(installCancelledMessage())
        return true
      }
      // 后端仍在执行、本页只是接回显示的任务：直接写入 False 取消。
      const next = new Set(cancellingExternal.value)
      next.add(uid)
      cancellingExternal.value = next
      try {
        await api.cancelInstall(uid)
        return true
      } catch (error) {
        const reset = new Set(cancellingExternal.value)
        reset.delete(uid)
        cancellingExternal.value = reset
        if (!disposed) message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
        return false
      }
    }
    // 先切到取消中，避免重复点击，也让轮询到达前界面就有反馈；同时记下取消意图，
    // 供仍在查询待完成记录或等待安装受理回执的流程在提交前后检查并收口。
    cancelRequested.add(uid)
    update({ ...current, cancelling: true })
    try {
      await api.cancelInstall(uid)
      return true
    } catch (error) {
      cancelRequested.delete(uid)
      const latest = tasks.value[uid] ?? current
      if (latest.phase === 'running' && latest.cancelling) update({ ...latest, cancelling: false })
      if (!disposed) message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
      return false
    }
  }

  /** 依次执行点选进队的安装；每项完成后回读目录，队列清空才释放全局锁。 */
  const drainQueue = async () => {
    try {
      while (queue.length) {
        const item = queue.shift()!
        if (disposed) {
          drop([item.row.uid, ...queue.map(rest => rest.row.uid)])
          item.settle(false)
          for (const rest of queue) rest.settle(false)
          queue = []
          break
        }
        const latest = options.latest?.(item.row.uid)
        if (
          latest &&
          (!installable(latest) ||
            (item.row.info?.update_available === true && latest.info?.update_available !== true))
        ) {
          // 排队期间已被前一项连带更新，或条目已不可安装：不再提交，回到未排队状态。
          drop([item.row.uid])
          item.settle(false)
          continue
        }
        const row = latest ?? item.row
        lock.retarget({ uid: row.uid, action: 'install' })
        let succeeded = false
        try {
          succeeded = await runOne(row)
          if (succeeded) await options.onInstalled?.()
        } catch {
          succeeded = false
        } finally {
          item.settle(succeeded)
        }
      }
    } finally {
      for (const rest of queue) rest.settle(false)
      queue = []
      drop(Object.values(tasks.value).flatMap(task => (task.phase === 'queued' ? [task.uid] : [])))
      queueActive.value = false
      worker = null
      lock.release()
    }
  }

  /**
   * 单个安装：当前没有其它插件操作时立刻占用全局锁执行；同一安装队列进行中时，
   * 后续点击按顺序进入「排队中」并自动接续执行。非安装操作占用锁时仍拒绝提交。
   */
  const install = (row: PluginCatalogDocument): Promise<boolean> => {
    if (!installable(row)) return Promise.resolve(false)
    if (isInstallPhaseActive(visibleTasks.value[row.uid]?.phase)) return Promise.resolve(false)
    if (!worker) {
      if (lock.busy.value || !lock.acquire({ uid: row.uid, action: 'install' })) {
        return Promise.resolve(false)
      }
      queueActive.value = true
    }
    rememberRow(row)
    update({
      uid: row.uid,
      pluginId: row.info?.plugin_name ?? null,
      upgrade: row.info?.update_available === true,
      phase: 'queued',
    })
    const pending = new Promise<boolean>(resolve => {
      queue.push({ row, settle: resolve })
    })
    if (!worker) worker = drainQueue()
    return pending
  }

  const installSequence = async (
    rows: readonly PluginCatalogDocument[]
  ): Promise<InstallSequenceResult> => {
    // 「全部更新」按顺序逐个执行；一项失败或所属页面已释放即停止，剩余条目回到未排队状态。
    // 前一项升级（可能跨重启）并回读后目录会变，每项执行前按最新条目重新判断。
    const result: InstallSequenceResult = { succeeded: [], failed: [], skipped: [] }
    const candidates = rows.filter(installable)
    if (!candidates.length || !lock.acquire({ uid: candidates[0].uid, action: 'install' }))
      return result
    for (const row of candidates) {
      rememberRow(row)
      update({
        uid: row.uid,
        pluginId: row.info?.plugin_name ?? null,
        upgrade: row.info?.update_available === true,
        phase: 'queued',
        batch: true,
      })
    }
    try {
      for (const [index, queued] of candidates.entries()) {
        if (disposed) {
          // 离开插件中心后不再派发剩余项；已交给后台的那一项按原机制收尾。
          result.skipped.push(...candidates.slice(index).map(item => item.uid))
          break
        }
        const row = options.latest ? options.latest(queued.uid) : queued
        if (!row || row.info?.update_available !== true || !installable(row)) {
          // 已无更新或不可安装：不提交命令，也不算失败。
          result.skipped.push(queued.uid)
          drop([queued.uid])
          continue
        }
        lock.retarget({ uid: row.uid, action: 'install' })
        if (await runOne(row)) {
          result.succeeded.push(row.uid)
          await options.onInstalled?.()
          continue
        }
        result.failed.push(row.uid)
        result.skipped.push(...candidates.slice(index + 1).map(item => item.uid))
        break
      }
    } finally {
      drop(Object.values(tasks.value).flatMap(task => (task.phase === 'queued' ? [task.uid] : [])))
      lock.release()
    }
    return result
  }

  const visibleTasks = computed(() => {
    const result = { ...tasks.value }
    for (const uid of options.activeInstalls?.() ?? []) {
      if (result[uid] && isInstallPhaseActive(result[uid].phase)) continue
      const row = options.latest?.(uid)
      if (row) {
        result[uid] = {
          uid,
          pluginId: row.info?.plugin_name ?? null,
          upgrade: row.info?.update_available === true,
          phase: 'running',
          cancelling: cancellingExternal.value.has(uid),
        }
      }
    }
    return result
  })

  async function previewUninstalls(uninstalls?: string[]) {
    const failure = conflictFailure.value
    if (!failure?.preview || !lock.acquire({ uid: failure.uid, action: 'install' })) return
    try {
      const operationId = failure.preview.operationId
      await requestPreview(() => window.electronAPI.pluginPreviewSolve(operationId, uninstalls))
    } finally {
      lock.release()
    }
  }

  return {
    conflictFailure,
    previewBusy,
    canRetryPreview,
    closeConflict,
    previewUninstalls,
    async retryConflict() {
      const failure = conflictFailure.value
      if (!failure?.report.retryable) return
      if (canRetryPreview.value) {
        await previewUninstalls()
        return
      }
      const row = options.latest?.(failure.uid)
      if (row) await install(row)
    },
    /** 按市场 uid 记录的任务；完成或失败的结果保留到该条目下次安装。 */
    tasks: visibleTasks,
    /** 正在执行（未排队、未结束）的任务。 */
    active: computed(
      () =>
        Object.values(visibleTasks.value).find(
          task => isInstallPhaseActive(task.phase) && task.phase !== 'queued'
        ) ?? null
    ),
    /** 非安装操作占用插件中心，或后台已有安装未收尾：安装按钮置灰；本页安装队列进行中仍可继续点选排队。 */
    installBlocked: computed(() => lock.busy.value && !queueActive.value),
    taskOf: (uid: string): InstallTask | null => visibleTasks.value[uid] ?? null,
    install,
    cancel,
    installSequence,
  }
}

export type PluginInstallationController = ReturnType<typeof usePluginInstallation>
