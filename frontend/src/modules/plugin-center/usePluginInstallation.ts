import { computed, getCurrentScope, onScopeDispose, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import type { PluginCatalogDocument } from '@/api'
import { OperationResultError, usePluginApi } from '@/core/plugins/usePluginApi'
import { apiErrorMessage } from '@/core/api/apiResult'
import { marketPluginIconSrc } from '@/core/plugins/pluginIcon'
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
import type { PluginBatchController } from './usePluginBatch'
import { byteProgressOf, stageElapsedPercent, stageProgressRangeOf } from './pluginMetrics'

export interface InstallTask {
  /** 市场条目 uid，也是安装命令的目标。 */
  uid: string
  pluginId: string | null
  upgrade: boolean
  phase: InstallPhase
  /** 安装运行中的真实步骤（Runtime/后端下发），没有时界面回落为阶段文案。 */
  detail?: string | null
  /** Runtime 上报的真实下载百分比（0–100）；总量未知时为空。 */
  progressPercent?: number | null
  /** Runtime 上报的已下载字节数与总字节数；非下载阶段为空。 */
  downloadedBytes?: number | null
  totalBytes?: number | null
  /** 已请求取消，正在等待后台停止下载/安装进程。 */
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

/** 后端/主进程在途安装的实时快照，供重新进入插件中心后与下载入口共享相同进度。 */
export interface ActiveInstallHint {
  uid: string
  phase?: InstallPhase
  detail?: string | null
  progressPercent?: number | null
  downloadedBytes?: number | null
  totalBytes?: number | null
  cancelling?: boolean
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
 * 受管桌面环境走批量直装通道（单任务顺序执行以支持多任务排队与取消）；
 * 其它环境仍回退到原安装命令。
 */
export function usePluginInstallation(
  lock: PluginOperationLock,
  options: {
    onInstalled?: () => Promise<unknown>
    /** 桌面受管环境：安装、升级通过批量通道直达执行。 */
    batch?: PluginBatchController
    /** 后端仍在执行的安装，离页后重新打开插件中心时也会显示。 */
    activeInstalls?: () => readonly ActiveInstallHint[]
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
  const i18n = useI18n()
  const t = i18n.t
  const te = typeof i18n.te === 'function' ? i18n.te.bind(i18n) : () => false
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
  /** 当前是否正由逐项安装队列持有全局锁（此时其它插件仍可点安装进入排队）。 */
  const queueActive = ref(false)
  /** 逐项安装队列按点击顺序执行；后端插件环境共用，真正提交仍须串行。 */
  let queue: Array<{ row: PluginCatalogDocument; settle: (succeeded: boolean) => void }> = []
  let worker: Promise<void> | null = null
  /** 本轮队列使用的安装通道（进入队列时确定，队列期间保持不变）。 */
  let queueBatchMode = false
  /** 正在执行的任务使用的通道，用于取消时分流。 */
  const runningEngine = new Map<string, 'batch' | 'legacy'>()
  /** 本地已进入运行态但可能仍在预检，尚未提交后端安装触发器。 */
  const submitted = new Set<string>()
  const cancelRequested = new Set<string>()
  /** 正在使用全局唯一预检服务的本地任务 uid；取消时据此只中止这一条预检。 */
  let previewUid: string | null = null
  /** 手动点选仍在排队的插件；离页前据此提示哪些项会被取消（批量「全部更新」仍按原约定处理）。 */
  const queuedManual = computed(() =>
    Object.values(tasks.value)
      .filter(task => task.phase === 'queued' && !task.batch)
      .map(task => ({
        uid: task.uid,
        name: metaByUid.get(task.uid)?.name ?? task.pluginId ?? task.uid,
      }))
  )
  // 所属页面释放后 usePluginApi 不再跟踪命令：此后提交的安装会在后台开始却没人收尾。
  let disposed = false
  let progressTicker: ReturnType<typeof setInterval> | null = null
  const stopProgressTicker = () => {
    if (progressTicker !== null) {
      clearInterval(progressTicker)
      progressTicker = null
    }
  }
  if (getCurrentScope())
    onScopeDispose(() => {
      disposed = true
      stopProgressTicker()
      closeConflict()
      // 离页后把本地任务交给全局下载入口按主进程在途批次重新接回，避免停在旧阶段。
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
      const visible = new Set(active.map(item => item.uid))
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

  const syncDownloadTask = (task: InstallTask) => {
    if (!isInstallPhaseActive(task.phase)) {
      removePluginDownloadTask(task.uid)
      return
    }
    const meta = metaByUid.get(task.uid) ?? options.meta?.(task.uid)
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
      progressPercent: task.progressPercent ?? null,
      downloadedBytes: task.downloadedBytes ?? null,
      totalBytes: task.totalBytes ?? null,
      cancelling: task.cancelling === true,
      batch: task.batch === true,
      cancel: () => cancel(task.uid),
    })
  }

  const update = (task: InstallTask) => {
    tasks.value = { ...tasks.value, [task.uid]: task }
    syncDownloadTask(task)
  }
  const drop = (uids: readonly string[]) => {
    const next = { ...tasks.value }
    for (const uid of uids) {
      delete next[uid]
      removePluginDownloadTask(uid)
    }
    tasks.value = next
  }

  const batchActivePhase = computed<InstallPhase | null>(() => {
    const phase = options.batch?.state.value.phase
    if (phase === 'handoff') return 'restarting'
    if (phase === 'planning' || phase === 'applying') return 'running'
    return null
  })
  const batchDetail = computed(() => options.batch?.state.value.message ?? null)
  const progressNow = ref(Date.now())
  const batchProgressSnapshot = computed(() => options.batch?.state.value.progress ?? null)
  const lastProgressAt = ref(0)
  watch(
    batchProgressSnapshot,
    progress => {
      lastProgressAt.value = progress ? Date.now() : 0
    },
    { immediate: true, flush: 'sync' }
  )
  const freshBatchProgress = computed(() => {
    // 读取 ticker 时间以在字节事件停止后及时退回阶段耗时进度。
    progressNow.value
    if (!batchProgressSnapshot.value || !lastProgressAt.value) return null
    if (progressNow.value - lastProgressAt.value > 1500) return null
    return batchProgressSnapshot.value
  })
  const batchByteProgress = computed(() => byteProgressOf(freshBatchProgress.value))
  const batchRuntimePercent = computed<number | null>(() => {
    const percent = freshBatchProgress.value?.percent
    if (typeof percent === 'number' && Number.isFinite(percent)) {
      return Math.max(0, Math.min(100, percent))
    }
    return batchByteProgress.value?.percent ?? null
  })
  let stageStartedAt = Date.now()
  let stageKey = ''
  const stageByteBase = ref<number | null>(null)
  const startProgressTicker = () => {
    if (progressTicker !== null) return
    progressTicker = setInterval(() => {
      progressNow.value = Date.now()
    }, 150)
    ;(progressTicker as unknown as { unref?: () => void }).unref?.()
  }
  watch(
    () => batchActivePhase.value !== null,
    active => {
      if (active) startProgressTicker()
      else stopProgressTicker()
    },
    { immediate: true }
  )
  watch(
    [
      () => options.batch?.state.value.phase,
      () => options.batch?.state.value.message,
      batchRuntimePercent,
    ],
    ([phase, message]) => {
      const key = `${phase ?? ''}|${message ?? ''}`
      const now = Date.now()
      if (key !== stageKey) {
        stageKey = key
        stageStartedAt = now
        progressNow.value = now
        stageByteBase.value = null
      }
      const range = stageProgressRangeOf(phase, message)
      if (range && batchRuntimePercent.value !== null && stageByteBase.value === null) {
        // 进入真实下载时记录当前时间推进到的位置，后续由真实字节比例从该位置推进到阶段上限。
        stageByteBase.value = stageElapsedPercent(range, Math.max(0, now - stageStartedAt))
      }
    },
    { immediate: true, flush: 'sync' }
  )
  const batchProgressPercent = computed(() => {
    const state = options.batch?.state.value
    const range = stageProgressRangeOf(state?.phase, state?.message)
    if (!range) return null
    const elapsed = Math.max(0, progressNow.value - stageStartedAt)
    const realPercent = batchRuntimePercent.value
    if (realPercent !== null) {
      const base = stageByteBase.value ?? stageElapsedPercent(range, elapsed)
      return Math.round(base + ((range.to - base) * realPercent) / 100)
    }
    // 无实时字节事件时，按当前真实步骤已消耗的时间在该步骤区间内平滑推进。
    return Math.round(stageElapsedPercent(range, elapsed))
  })
  // 阶段切换时区间会重算；在这里统一做峰值保持，让插件卡片、更新详情和下载中心拿到同一个值。
  const batchPeakPercent = ref<number | null>(null)
  watch(
    batchActivePhase,
    phase => {
      if (phase === null) batchPeakPercent.value = null
    },
    { flush: 'sync' }
  )
  const stableBatchProgressPercent = computed(() => {
    const raw = batchProgressPercent.value
    const peak = batchPeakPercent.value
    if (raw === null) return peak
    return peak === null ? raw : Math.max(peak, raw)
  })
  watch(
    stableBatchProgressPercent,
    value => {
      if (batchActivePhase.value !== null && value !== null) batchPeakPercent.value = value
    },
    { flush: 'sync', immediate: true }
  )

  /** 批量通道：把单个插件交给现有批量直装流程，并继承实时步骤与百分比。 */
  const runBatchOne = async (row: PluginCatalogDocument, upgrade?: boolean): Promise<boolean> => {
    const controller = options.batch
    if (!controller) return false
    const { plugin_name, package_name, version } = row.info ?? {}
    if (!plugin_name || !package_name || !version) return false
    rememberRow(row)
    const existing = tasks.value[row.uid]
    const task: InstallTask = {
      ...(existing ?? {}),
      uid: row.uid,
      pluginId: plugin_name,
      upgrade: upgrade ?? row.info?.update_available === true,
      phase: 'running',
      detail: null,
      progressPercent: null,
      downloadedBytes: null,
      totalBytes: null,
      cancelling: false,
    }
    closeConflict()
    update(task)
    runningEngine.set(row.uid, 'batch')
    const snapshot = () => tasks.value[task.uid] ?? task
    try {
      const result = await controller.runDirect({
        installs: [{ uid: row.uid, pluginName: plugin_name, packageName: package_name, version }],
        uninstalls: [],
      })
      const current = snapshot()
      if (result.phase === 'done') {
        update({
          ...current,
          phase: 'succeeded',
          detail: null,
          progressPercent: null,
          downloadedBytes: null,
          totalBytes: null,
          cancelling: false,
        })
        if (!disposed)
          message.success(t(task.upgrade ? 'core.plugins.upgraded' : 'core.plugins.installed'))
        return true
      }
      if (result.phase === 'cancelled' || current.phase === 'cancelled') {
        update({
          ...current,
          phase: 'cancelled',
          detail: null,
          progressPercent: null,
          downloadedBytes: null,
          totalBytes: null,
          cancelling: false,
        })
        if (!disposed) message.info(installCancelledMessage())
        return false
      }
      update({
        ...current,
        phase: 'failed',
        detail: null,
        progressPercent: null,
        downloadedBytes: null,
        totalBytes: null,
        cancelling: false,
      })
      if (result.phase === 'rolled_back') message.error(t('bootstrap.pluginBatch.rolledBack'))
      else if (result.phase === 'failed' && !result.report)
        message.error(result.message || t('core.plugins.actionFailed'))
      return false
    } catch (error) {
      const current = snapshot()
      const cancelled = current.cancelling === true || current.phase === 'cancelled'
      update({
        ...current,
        phase: cancelled ? 'cancelled' : 'failed',
        detail: null,
        progressPercent: null,
        downloadedBytes: null,
        totalBytes: null,
        cancelling: false,
      })
      if (cancelled) {
        if (!disposed) message.info(installCancelledMessage())
      } else if (!disposed) {
        message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
      }
      return false
    } finally {
      runningEngine.delete(row.uid)
    }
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
    runningEngine.set(row.uid, 'legacy')
    const snapshot = () => tasks.value[task.uid] ?? task
    let preview: OnlinePluginPreview | undefined
    try {
      const { plugin_name, package_name, version } = row.info ?? {}
      const desktop = typeof window === 'undefined' ? undefined : window.electronAPI
      if (plugin_name && package_name && version && desktop?.pluginPreviewOpen) {
        previewBusy.value = true
        previewUid = row.uid
        try {
          preview = await desktop.pluginPreviewOpen({
            pluginName: plugin_name,
            packageName: package_name,
            version,
          })
        } finally {
          previewBusy.value = false
          if (previewUid === row.uid) previewUid = null
        }
        if (disposed) return false
        if (cancelRequested.has(row.uid)) {
          cancelRequested.delete(row.uid)
          return false
        }
        if ('report' in preview && preview.report) {
          conflictFailure.value = { uid: row.uid, report: preview.report, preview }
          update({ ...snapshot(), phase: 'failed', detail: null, cancelling: false })
          return false
        }
        await desktop.pluginPreviewCancel?.()
        if (disposed) return false
        if (cancelRequested.has(row.uid)) {
          cancelRequested.delete(row.uid)
          return false
        }
      }
      submitted.add(row.uid)
      try {
        // 旧版安装命令已在 Runtime 统一后退役，仅批量直装通道可用。
        throw new OperationResultError('unknown', t('bootstrap.pluginConflict.runtimeUnsupported'))
      } finally {
        submitted.delete(row.uid)
      }
      cancelRequested.delete(row.uid)
      update({ ...snapshot(), phase: 'succeeded', detail: null, cancelling: false })
      if (!disposed)
        message.success(t(task.upgrade ? 'core.plugins.upgraded' : 'core.plugins.installed'))
      return true
    } catch (error) {
      const cancelled = cancelRequested.has(row.uid) || isCancelledOutcome(error)
      const alreadyCancelled = snapshot().phase === 'cancelled'
      cancelRequested.delete(row.uid)
      if (cancelled) {
        // 预检阶段已经就地标记取消：中止预检带来的报错不能再覆盖为失败或重复提示。
        update({ ...snapshot(), phase: 'cancelled', detail: null, cancelling: false })
        if (!disposed && !alreadyCancelled) message.info(installCancelledMessage())
        return false
      }
      update({ ...snapshot(), phase: 'failed', detail: null, cancelling: false })
      const conflictReport = (error as { conflictReport?: PluginConflictReport }).conflictReport
      if (error instanceof OperationResultError && conflictReport) {
        conflictFailure.value = {
          uid: row.uid,
          report: conflictReport,
          preview: preview && 'availability' in preview ? preview : undefined,
        }
      } else if (!disposed) {
        message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
      }
      return false
    } finally {
      runningEngine.delete(row.uid)
    }
  }

  const cancelBackendInstall = async (uid: string) => {
    const cancelInstall = (api as { cancelInstall?: (target: string) => Promise<unknown> })
      .cancelInstall
    if (typeof cancelInstall === 'function') await cancelInstall.call(api, uid)
  }

  /** 请求取消排队或正在下载/安装的插件：排队项直接移出队列，运行中的通知当前安装通道取消。 */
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
      update({
        ...current,
        phase: 'cancelled',
        detail: null,
        progressPercent: null,
        cancelling: false,
      })
      message.info(installCancelledMessage())
      return true
    }
    if (current.phase !== 'running' || current.cancelling) return false
    const batchController = options.batch
    const batchPhase = batchController?.state.value.phase
    const batchOwnsTask =
      !!batchController &&
      (batchPhase === 'planning' || batchPhase === 'applying') &&
      batchController.draft.value.installs.some(item => item.uid === uid)
    if (batchOwnsTask) {
      update({ ...current, cancelling: true })
      try {
        await batchController.cancel()
        return true
      } catch (error) {
        const latest = tasks.value[uid] ?? current
        if (latest.phase === 'running' && latest.cancelling)
          update({ ...latest, cancelling: false })
        if (!disposed) message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
        return false
      }
    }
    if (!localTask || !submitted.has(uid)) {
      if (localTask) {
        // 预检阶段尚未提交后端安装触发器：立即标记取消并复用既有预检中止入口停止当前预检，
        // 让这一项尽快退出，队列继续后面的条目；预检随后报错也不会覆盖取消状态。
        cancelRequested.add(uid)
        update({ ...current, phase: 'cancelled', detail: null, cancelling: false })
        message.info(installCancelledMessage())
        if (previewUid === uid) {
          const desktop = typeof window === 'undefined' ? undefined : window.electronAPI
          void desktop?.pluginPreviewCancel?.().catch(() => {})
        }
        return true
      }
      // 后端仍在执行、本页只是接回显示的任务：直接请求后台取消。
      const next = new Set(cancellingExternal.value)
      next.add(uid)
      cancellingExternal.value = next
      try {
        await cancelBackendInstall(uid)
        return true
      } catch (error) {
        const reset = new Set(cancellingExternal.value)
        reset.delete(uid)
        cancellingExternal.value = reset
        if (!disposed) message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
        return false
      }
    }
    // 先切到取消中，避免重复点击，也让轮询到达前界面就有反馈；同时记下取消意图。
    cancelRequested.add(uid)
    update({ ...current, cancelling: true })
    try {
      await cancelBackendInstall(uid)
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
        let succeeded = false
        try {
          succeeded = queueBatchMode ? await runBatchOne(row) : await runOne(row)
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
      queueBatchMode = false
      worker = null
      lock.release()
    }
  }

  /**
   * 单个安装：当前没有其它插件操作时立刻占用全局锁执行；同一安装队列进行中时，
   * 后续点击按顺序进入「排队中」并自动接续执行。非安装操作占用锁时仍拒绝提交。
   */
  const install = async (row: PluginCatalogDocument): Promise<boolean> => {
    if (!installable(row)) return false
    if (isInstallPhaseActive(visibleTasks.value[row.uid]?.phase)) return false
    if (!worker) {
      if (lock.busy.value) return false
      let useBatch = false
      if (options.batch) {
        try {
          useBatch = await options.batch.enabled()
        } catch {
          return false
        }
      }
      // 等待能力探测期间可能已有别的安装启动了队列：有队列时直接入队；否则这里抢占锁。
      if (!worker) {
        if (lock.busy.value || !lock.acquire({ uid: row.uid, action: 'install' })) return false
        queueBatchMode = useBatch
        queueActive.value = true
      }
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
    if (!candidates.length || lock.busy.value) return result
    let useBatch = false
    if (options.batch) {
      try {
        useBatch = await options.batch.enabled()
      } catch {
        return result
      }
    }
    if (!lock.acquire({ uid: candidates[0].uid, action: 'install' })) return result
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
        const succeeded = useBatch ? await runBatchOne(row, true) : await runOne(row)
        if (succeeded) {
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
    const activePhase = batchActivePhase.value
    if (activePhase && options.batch) {
      for (const item of options.batch.draft.value.installs) {
        const row = options.latest?.(item.uid)
        const existing = result[item.uid]
        result[item.uid] = {
          ...(existing ?? {}),
          uid: item.uid,
          pluginId: item.pluginName,
          upgrade: row?.info?.update_available === true || existing?.upgrade === true,
          phase: activePhase,
          detail: batchDetail.value,
          progressPercent: activePhase ? stableBatchProgressPercent.value : null,
          downloadedBytes:
            activePhase === 'running' ? (batchByteProgress.value?.current ?? null) : null,
          totalBytes: activePhase === 'running' ? (batchByteProgress.value?.total ?? null) : null,
          cancelling: existing?.cancelling === true,
        }
      }
    }
    for (const active of options.activeInstalls?.() ?? []) {
      const uid = active.uid
      if (result[uid] && isInstallPhaseActive(result[uid].phase)) continue
      const row = options.latest?.(uid)
      if (row) {
        result[uid] = {
          uid,
          pluginId: row.info?.plugin_name ?? null,
          upgrade: row.info?.update_available === true,
          phase: active.phase ?? 'running',
          detail: active.detail ?? null,
          progressPercent: active.progressPercent ?? null,
          downloadedBytes: active.downloadedBytes ?? null,
          totalBytes: active.totalBytes ?? null,
          cancelling: active.cancelling ?? cancellingExternal.value.has(uid),
        }
      }
    }
    return result
  })

  // 实时步骤、真实百分比和队列阶段由 visibleTasks 汇总后再镜像到全局下载中心。
  watch(
    visibleTasks,
    next => {
      for (const task of Object.values(next)) syncDownloadTask(task)
    },
    { immediate: true }
  )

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
    queuedManual,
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
