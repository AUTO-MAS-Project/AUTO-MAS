import {
  isDevelopmentEnvironment as isDev,
  managesBackendProcess,
} from '@/platform/runtime/environment'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { formatRuntimeProgress } from './runtimeProgress'
import { finishInitializationEntry } from './finishInitializationEntry'
import { beginAnalyticsOperation, beginInitializationAnalytics } from '@/platform/telemetry/analytics'
import type { AnalyticsEventProps } from '@/platform/telemetry/analyticsTypes'
import { getBackendVersion } from '@/modules/update/public/useVersionService'
import { useBackendI18nStore } from '@/platform/i18n/backendI18n'
import { canRestoreWorkspace, decideFailureActions } from '@/app/bootstrap/initializationDecision'
import {
  getInitializationStageKey,
  getInitializationStageStatus,
  initializationStages,
} from './initializationPresentation'
import {
  EMPTY_NETWORK_ACTIVITY,
  formatNetworkDetails,
  reduceNetworkActivity,
} from './networkActivity'
import type {
  InstallStageResult,
  RuntimeDoctorCheck,
  RuntimeFailureFields,
  RuntimeInitMode,
} from '@/platform/types/electron'
import type { LaunchStep } from '@/platform/runtime/launchTypes'
import type {
  StartupRetry,
  StartupPlan,
} from '../../../electron/services/runtime/pluginConflictReport'
import type {
  FailureAction,
  FailureActionKind,
  FailureNoticeKind,
} from '@/app/bootstrap/initializationDecision'
import type { InitializationStepKey, InitializationStepStatus } from './initializationPresentation'
import type {
  NetworkActivity,
  NetworkActivityPayload,
  NetworkDetailLabels,
} from './networkActivity'

export function useInitializationFlow(pluginBatchRepair?: string) {
  const { t } = useI18n()
  const logger = window.electronAPI.getLogger('初始化流程')

  interface StepDefinition {
    key: InitializationStepKey
    canSkip: boolean
  }

  interface StepState {
    status: InitializationStepStatus
    message: string
    runtimeProgress?: NetworkActivityPayload
    messageKey?: string
    progress: number
    progressIndeterminate: boolean
    failureActions: FailureAction[]
    failureNotice: FailureNoticeKind | null
    startupBlocked?: boolean
    failureLogs: string
    conflictReport?: NonNullable<RuntimeFailureFields['runtimeFailure']>['conflictReport']
    failureLogPath: string
    doctorChecks: RuntimeDoctorCheck[] | null
    doctorRunning: boolean
  }

  interface ProgressPayload extends NetworkActivityPayload {
    stage?: string
    progress?: number
    message?: string
    status?: 'started' | 'running' | 'completed' | 'failed'
    indeterminate?: boolean
  }

  const steps: readonly StepDefinition[] = [
    { key: 'python', canSkip: false },
    { key: 'pip', canSkip: false },
    { key: 'git', canSkip: false },
    { key: 'repository', canSkip: true },
    { key: 'dependency', canSkip: true },
    { key: 'backend', canSkip: true },
  ]

  function createStepState(): StepState {
    return {
      status: 'waiting',
      message: '',
      progress: 0,
      progressIndeterminate: true,
      failureActions: [],
      failureNotice: null,
      failureLogs: '',
      failureLogPath: '',
      doctorChecks: null,
      doctorRunning: false,
    }
  }

  const stepStates = ref<Record<InitializationStepKey, StepState>>({
    python: createStepState(),
    pip: createStepState(),
    git: createStepState(),
    repository: createStepState(),
    dependency: createStepState(),
    backend: createStepState(),
  })

  let disposed = false
  const currentStepIndex = ref(0)
  const runtimeMode = ref<RuntimeInitMode>(isDev ? 'development' : 'managed')
  /** Runtime 报上来的测速结果与当前下载文件，只在 Runtime 链路有内容；页面级，不分段。 */
  const networkActivity = ref<NetworkActivity>(EMPTY_NETWORK_ACTIVITY)
  const runtimeFallbackLogPath = ref('')
  const flowKind = ref<'first-run' | 'update' | 'startup'>('first-run')
  let analyticsAttempt: ReturnType<
    typeof beginAnalyticsOperation<'initialization_finished_v2'>
  > | null = null
  let skippedStage = false
  const ensureAnalyticsAttempt = () => {
    if (!analyticsAttempt) {
      analyticsAttempt = beginInitializationAnalytics()
      skippedStage = false
    }
  }
  const failAnalyticsAttempt = (
    stage: AnalyticsEventProps['initialization_finished_v2']['failed_stage'],
    outcome: 'failure' | 'cancelled' = 'failure'
  ) => {
    analyticsAttempt?.finish({
      outcome,
      flow_kind: flowKind.value,
      runtime_mode: managesBackendProcess() ? runtimeMode.value : 'unknown',
      failed_stage: stage,
    })
    analyticsAttempt = null
  }

  const version = import.meta.env.VITE_APP_VERSION
  const targetBranch = ref(isDev ? 'dev' : `release/${version}`)

  const RUNTIME_TAKEOVER_STEPS = new Set<InitializationStepKey>(['pip', 'git'])

  let initializationTimer: ReturnType<typeof setTimeout> | null = null

  const currentStep = computed(() => steps[currentStepIndex.value])
  const currentState = computed(() => stepStates.value[currentStep.value.key])
  const activeStageKey = computed(() => getInitializationStageKey(currentStep.value.key))
  const resources = useBackendI18nStore()
  const enteringApp = ref(false)
  // 词表就绪到首页接管之间不能重新挂载启动面板。用户返回修复时 cancelEntry 会清除 requested。
  const isBackendStep = computed(
    () => currentStep.value.key === 'backend' && !(enteringApp.value && resources.requested)
  )
  const hasFailed = computed(() => currentState.value.status === 'failed')

  const presentationStages = computed(() => {
    const statuses = Object.fromEntries(
      steps.map(step => [step.key, stepStates.value[step.key].status])
    ) as Record<InitializationStepKey, InitializationStepStatus>

    return initializationStages.map(stage => ({
      key: stage.key,
      status: getInitializationStageStatus(stage.key, statuses),
    }))
  })

  /**
   * 步骤条只在真的会跑安装的路径上出现。
   *
   * `startup` 是静默启动失败后回落到本页的路径，前五步在挂载时就被标成完成，
   * 这一趟一件都没做，画出来只是演一个没发生的过程。
   */
  const launchSteps = computed<LaunchStep[]>(() => {
    if (flowKind.value === 'startup') return []

    return presentationStages.value.map(stage => ({
      key: stage.key,
      label: t(`bootstrap.init.steps.${stage.key}`),
      state:
        stage.status === 'success'
          ? 'done'
          : stage.key === activeStageKey.value
            ? 'current'
            : 'todo',
    }))
  })

  const statusTitle = computed(() => {
    // 在显示时翻译，保留原文和事件字段，语言变化不必重跑初始化。
    if (currentState.value.status === 'processing' && currentState.value.message) {
      return currentState.value.messageKey
        ? t(currentState.value.messageKey)
        : formatRuntimeProgress(currentState.value.runtimeProgress ?? {}, t) ||
            currentState.value.message
    }
    if (flowKind.value === 'update') return t('bootstrap.launch.updating')
    return t('bootstrap.launch.preparing')
  })

  const statusHint = computed(() =>
    flowKind.value === 'startup' ? '' : t('bootstrap.launch.firstRunEstimate')
  )

  const statusProgress = computed(() =>
    currentState.value.progressIndeterminate ? undefined : currentState.value.progress
  )

  const networkDetailLabels: NetworkDetailLabels = {
    transferSource: source => t('bootstrap.launch.transferSource', { source }),
    probeUnavailable: source => t('bootstrap.launch.probeUnavailable', { source }),
    sourceOrder: (kind, sources) => t('bootstrap.launch.sourceOrder', { kind, sources }),
  }

  /**
   * 进度条下面的网络细节，最多两行：测速时是「各源实测」+「最终顺序」，下载时是
   * 「文件名」+「已下载 / 总量 · 速度 · 来源」。
   *
   * 本次运行一次都没出现过细节（旧版 Runtime、还没到有字段的阶段）时为 undefined，
   * LaunchStatus 不占位，界面与以前一致；出现过之后就一直交给它一个数组（哪怕为空），
   * 让两行的位置留着，细节出现和消失时步骤条不会上下跳。
   */
  const statusDetails = computed<string[] | undefined>(() => {
    const lines = formatNetworkDetails(networkActivity.value, networkDetailLabels)
    if (lines === undefined) return undefined
    return currentState.value.status === 'processing' ? lines : []
  })

  const failureProps = computed(() => {
    const step = currentStep.value
    const state = currentState.value

    return {
      title: t(`bootstrap.init.steps.${activeStageKey.value}`),
      message: state.messageKey ? t(state.messageKey) : state.message,
      failureActions: state.failureActions,
      failureNotice: state.failureNotice,
      failureLogs: state.failureLogs,
      conflictReport: state.conflictReport,
      startupBlocked: state.startupBlocked,
      doctorChecks: state.doctorChecks,
      doctorRunning: state.doctorRunning,
      runtimeMode: runtimeMode.value,
      showSkipButton: step.canSkip && !state.startupBlocked,
    }
  })

  logger.info(`当前环境: ${isDev ? '开发环境' : '生产环境'}, 目标分支: ${targetBranch.value}`)

  function readProgressPayload(value: unknown): ProgressPayload {
    if (!value || typeof value !== 'object') return {}
    const raw = value as Record<string, unknown>
    return {
      stage: typeof raw.stage === 'string' ? raw.stage : undefined,
      progress: typeof raw.progress === 'number' ? raw.progress : undefined,
      message: typeof raw.message === 'string' ? raw.message : undefined,
      indeterminate: typeof raw.indeterminate === 'boolean' ? raw.indeterminate : undefined,
      status:
        raw.status === 'started' ||
        raw.status === 'running' ||
        raw.status === 'completed' ||
        raw.status === 'failed'
          ? raw.status
          : undefined,
      runtimeStage: typeof raw.runtimeStage === 'string' ? raw.runtimeStage : undefined,
      runtimeStatus: typeof raw.runtimeStatus === 'string' ? raw.runtimeStatus : undefined,
      item: typeof raw.item === 'string' ? raw.item : undefined,
      source: typeof raw.source === 'string' ? raw.source : undefined,
      targetVersion: typeof raw.targetVersion === 'string' ? raw.targetVersion : undefined,
      sourceName: typeof raw.sourceName === 'string' ? raw.sourceName : undefined,
      sourceIndex: typeof raw.sourceIndex === 'number' ? raw.sourceIndex : undefined,
      sourceCount: typeof raw.sourceCount === 'number' ? raw.sourceCount : undefined,
      bytesPerSecond: typeof raw.bytesPerSecond === 'number' ? raw.bytesPerSecond : undefined,
      current: typeof raw.current === 'number' ? raw.current : undefined,
      total: typeof raw.total === 'number' ? raw.total : undefined,
    }
  }

  function handleProgress(stepKey: InitializationStepKey, value: unknown) {
    const state = stepStates.value[stepKey]
    const progress = readProgressPayload(value)
    state.runtimeProgress = progress
    state.messageKey = undefined
    const previousStatus = state.status
    const previousMessage = state.message
    networkActivity.value = reduceNetworkActivity(networkActivity.value, progress)

    // 单个下载完成时整个步骤可能仍在运行。只有旧版无状态事件才按百分比判定完成。
    if (
      progress.status === 'completed' ||
      (progress.status === undefined && (progress.progress ?? 0) >= 100)
    ) {
      state.status = 'success'
      state.message = progress.message || ''
      state.progress = 100
      state.progressIndeterminate = false
    } else if (progress.status === 'failed') {
      state.status = 'failed'
      state.message = progress.message || ''
      state.messageKey = progress.message ? undefined : 'bootstrap.init.msg.execFailed'
      state.progressIndeterminate = false
    } else {
      state.status = 'processing'
      state.message = progress.message || ''
      // 旧安装器切换阶段时会发送 0，保留已经展示的进度。
      if (progress.progress !== undefined && (progress.progress > 0 || state.progress === 0)) {
        state.progress = Math.min(100, Math.max(0, Math.round(progress.progress)))
      }
      state.progressIndeterminate = progress.indeterminate ?? progress.progress === undefined
    }

    if (progress.runtimeStatus === 'retrying') state.messageKey = 'bootstrap.init.msg.autoRetry'
    else if (state.message === 'bootstrap.init.msg.backingUpUpgrade')
      state.messageKey = state.message
    if (previousStatus !== state.status || previousMessage !== state.message) {
      logger.info(`[${stepKey}] ${state.message || state.status}`)
    }
  }

  function applyFailure(
    state: StepState,
    stepKey: InitializationStepKey,
    failure: RuntimeFailureFields
  ) {
    const plan = decideFailureActions({
      code: failure.code,
      retryable: failure.retryable,
      remediation: failure.remediation,
      stage: stepKey,
      runtimeMode: runtimeMode.value,
    })

    state.failureActions = plan.actions
    state.failureNotice = plan.notice
    state.failureLogs = failure.logs ?? ''
    state.conflictReport = failure.runtimeFailure?.conflictReport
    state.startupBlocked =
      failure.code === 'STARTUP_BLOCKED' || !!state.conflictReport?.startupOutcome
    state.failureLogPath = failure.logPath ?? ''
    state.doctorChecks = null
    state.doctorRunning = false

    logger.info(
      `[${stepKey}] 失败处置 - code: ${failure.code ?? '无'}, retryable: ${failure.retryable ?? '无'}, ` +
        `动作: ${plan.actions.map(action => action.kind).join(', ') || '无'}`
    )
    return plan
  }

  function markStepTakenOver(state: StepState) {
    state.status = 'success'
    state.message = ''
    state.progress = 100
    state.progressIndeterminate = false
    state.failureActions = []
    state.failureNotice = null
  }

  const showRecovery = (
    result?: {
      installCheckFailed?: boolean
      installLaunchFailed?: boolean
      recoveryKind?: 'hot' | 'plugins'
      recoveryMessage?: string
    } | null
  ) => {
    if (result?.installLaunchFailed)
      message.warning(t('bootstrap.pluginConflict.recovered.launch'), 8)
    if (result?.installCheckFailed)
      message.warning(t('bootstrap.pluginConflict.recovered.install'), 8)
    if (result?.recoveryKind)
      message.warning(
        t(`bootstrap.pluginConflict.recovered.${result.recoveryKind}`, {
          reason: result.recoveryMessage || t('bootstrap.init.msg.initFailed'),
        }),
        8
      )
  }
  const startupPlan = ref<StartupPlan>()
  async function respondStartupPlan(accepted: boolean) {
    const plan = startupPlan.value
    if (!plan) return
    await window.electronAPI.respondStartupPlan(plan.operationId, accepted)
    if (startupPlan.value === plan) startupPlan.value = undefined
  }
  function handleRuntimeInitializationProgress(progress: {
    startupPlan?: StartupPlan
    stage: string
    progress: number
    message: string
    status?: 'started' | 'running' | 'completed' | 'failed'
  }) {
    if (progress.stage === 'dependency') startupPlan.value = progress.startupPlan
    if (progress.stage === 'mirror' || progress.stage === 'complete') return
    if (!steps.some(step => step.key === progress.stage)) return

    const stepKey = progress.stage as InitializationStepKey
    if (RUNTIME_TAKEOVER_STEPS.has(stepKey)) return

    currentStepIndex.value = steps.findIndex(step => step.key === stepKey)
    handleProgress(stepKey, progress)
  }

  function markStepFailed(
    stepKey: InitializationStepKey,
    errorMessage: string,
    failure: RuntimeFailureFields
  ) {
    failAnalyticsAttempt(
      failure.failureOrigin === 'runtime_binary' ? 'runtime_binary' : stepKey,
      failure.code === 'OPERATION_CANCELLED' ? 'cancelled' : 'failure'
    )
    const state = stepStates.value[stepKey]
    state.status = 'failed'
    state.messageKey = errorMessage ? undefined : 'bootstrap.init.msg.execFailed'
    state.message = errorMessage
    logger.error(`步骤 ${stepKey} 失败: ${errorMessage}`)

    applyFailure(state, stepKey, failure)
  }

  async function executeRuntimeInitialization(): Promise<boolean> {
    if (flowKind.value === 'startup') flowKind.value = 'update'
    ensureAnalyticsAttempt()
    try {
      const result = await window.electronAPI.initialize(targetBranch.value, false)

      if (!result.success) {
        const failedStep = steps.find(
          step => step.key === result.failedStage && !RUNTIME_TAKEOVER_STEPS.has(step.key)
        )
        const failedStepKey = failedStep?.key ?? 'python'
        currentStepIndex.value = steps.findIndex(step => step.key === failedStepKey)
        markStepFailed(failedStepKey, result.error || '', result)
        return false
      }

      for (const step of steps.slice(0, -1)) {
        const state = stepStates.value[step.key]
        state.status = 'success'
        state.progress = 100
        state.progressIndeterminate = false
      }

      currentStepIndex.value = steps.length - 1
      logger.info('Runtime bootstrap 完成，准备启动后端')
      return true
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error)
      currentStepIndex.value = 0
      markStepFailed('python', errorMessage, {})
      return false
    }
  }

  function isRuntimeTakenOver(stepKey: InitializationStepKey): boolean {
    return RUNTIME_TAKEOVER_STEPS.has(stepKey)
  }

  async function executeStep(stepKey: InitializationStepKey, rebuild = false): Promise<boolean> {
    const state = stepStates.value[stepKey]

    if (isRuntimeTakenOver(stepKey)) {
      markStepTakenOver(state)
      return true
    }

    state.status = 'processing'
    state.message = ''
    state.progress = 0
    state.progressIndeterminate = true
    networkActivity.value = EMPTY_NETWORK_ACTIVITY

    try {
      const api = window.electronAPI
      let result: InstallStageResult

      switch (stepKey) {
        case 'python':
          if (!rebuild) return executeRuntimeInitialization()
          result = await api.installPython(true)
          break
        case 'pip':
        case 'git':
          return true
        case 'repository':
          result = await api.pullRepository(rebuild)
          break
        case 'dependency':
          result = await api.installDependencies(rebuild)
          break
        case 'backend':
          return true
      }

      if (!result.success) {
        const failedStep =
          steps.find(
            step => step.key === result.failedStage && !RUNTIME_TAKEOVER_STEPS.has(step.key)
          )?.key ?? stepKey
        currentStepIndex.value = steps.findIndex(step => step.key === failedStep)
        markStepFailed(failedStep, result.error || '', result)
        return false
      }

      state.status = 'success'
      state.message = ''
      logger.info(`步骤 ${stepKey} 完成`)
      return true
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error)
      markStepFailed(stepKey, errorMessage, {})
      return false
    }
  }

  async function startInitialization(startIndex = 0) {
    ensureAnalyticsAttempt()
    logger.info('开始初始化流程')

    try {
      if (startIndex === 0) {
        const success = await executeRuntimeInitialization()
        if (!success) logger.warn('Runtime 初始化失败，等待用户处理')
        return
      }

      for (let index = startIndex; index < steps.length; index += 1) {
        const step = steps[index]
        currentStepIndex.value = index
        if (!(await executeStep(step.key))) return
      }

      logger.info('初始化准备完成，等待后端启动')
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error)
      logger.error(`初始化失败: ${errorMessage}`)
      failAnalyticsAttempt('unknown')
      message.error(t('bootstrap.init.msg.initFailed'))
    }
  }

  function recordRecoveryAction(
    action: AnalyticsEventProps['initialization_recovery_selected']['action']
  ) {
    beginAnalyticsOperation('initialization_recovery_selected').finish({
      action,
      stage: currentStep.value.key,
      mirror_kind: 'default',
    })
  }

  /** 后端失败页的重试与查看日志由面板本地执行，这里只补恢复选择观察。 */
  function handleBackendRecoveryAction(kind: FailureActionKind) {
    recordRecoveryAction(kind)
  }

  function resetFailureState(state: StepState) {
    state.conflictReport = undefined
    state.messageKey = undefined
    state.runtimeProgress = undefined
    state.failureActions = []
    state.failureNotice = null
    state.failureLogs = ''
    state.doctorChecks = null
  }

  async function continueAfterCurrentStep() {
    for (let index = currentStepIndex.value + 1; index < steps.length; index += 1) {
      currentStepIndex.value = index
      if (!(await executeStep(steps[index].key))) return false
    }
    return true
  }

  async function handleSkip() {
    recordRecoveryAction('skip')
    ensureAnalyticsAttempt()
    skippedStage = true
    const step = currentStep.value
    const state = stepStates.value[step.key]

    state.status = 'success'
    state.message = ''
    resetFailureState(state)
    message.warning(
      t('bootstrap.init.msg.skippedStep', {
        step: t(`bootstrap.init.steps.${activeStageKey.value}`),
      })
    )

    if (step.key === 'backend') {
      await handleLocalEnterApp()
      return
    }

    if (await continueAfterCurrentStep()) logger.info('跳过当前阶段后，初始化流程继续完成')
  }

  async function handleRetry(rebuild = false) {
    ensureAnalyticsAttempt()
    const step = currentStep.value
    const state = stepStates.value[step.key]
    resetFailureState(state)

    logger.info(`重试 ${step.key}${rebuild ? '（重建环境）' : ''}`)
    if (await executeStep(step.key, rebuild)) await continueAfterCurrentStep()
  }

  function resetRuntimeInitializationState() {
    // 补装或更新 Runtime 后重新完整准备，不能沿用之前的步骤完成标记。
    currentStepIndex.value = 0
    for (const step of steps) stepStates.value[step.key] = createStepState()
    for (const stepKey of RUNTIME_TAKEOVER_STEPS) markStepTakenOver(stepStates.value[stepKey])
    networkActivity.value = EMPTY_NETWORK_ACTIVITY
  }

  function handleMissingRuntimeFailure(
    errorMessage: string,
    failure: RuntimeFailureFields
  ): boolean {
    if (runtimeMode.value !== 'managed' || failure.code !== 'RUNTIME_NOT_FOUND') return false
    resetRuntimeInitializationState()
    markStepFailed('python', errorMessage, { ...failure, failureOrigin: 'runtime_binary' })
    return true
  }

  async function handleRuntimeUpdated() {
    ensureAnalyticsAttempt()
    resetRuntimeInitializationState()
    stepStates.value.python.status = 'processing'
    stepStates.value.python.messageKey = 'bootstrap.init.failure.runtimeRestarting'
    stepStates.value.python.message = t('bootstrap.init.failure.runtimeRestarting')
    await startInitialization(0)
  }

  function handleBackendStatusChange(
    status: 'waiting' | 'starting' | 'running' | 'success' | 'failed'
  ) {
    if (status === 'starting' || status === 'running') ensureAnalyticsAttempt()
    stepStates.value.backend.status =
      status === 'starting' || status === 'running' ? 'processing' : status
  }

  async function handleBackendComplete() {
    const state = stepStates.value.backend
    state.status = 'success'
    state.message = ''

    await window.electronAPI.setInitializedVersion?.(version)
    await getBackendVersion()
    await handleLocalEnterApp()
  }

  async function handleBackendError(errorMessage: string, failure: RuntimeFailureFields = {}) {
    if (handleMissingRuntimeFailure(errorMessage, failure)) return
    const state = stepStates.value.backend
    state.status = 'failed'
    state.messageKey = undefined
    state.message = errorMessage

    if (
      failure.code === 'DEPENDENCY_SYNC_FAILED' ||
      failure.code === 'ENVIRONMENT_BROKEN' ||
      (runtimeMode.value === 'managed' && canRestoreWorkspace(failure.code))
    ) {
      // 启动时应用后台更新也可能需要修复依赖，复用安装阶段的失败处置。
      state.status = 'waiting'
      currentStepIndex.value = steps.findIndex(step => step.key === 'dependency')
      markStepFailed('dependency', errorMessage, failure)
    }
    failAnalyticsAttempt(
      'backend',
      failure.code === 'OPERATION_CANCELLED' ? 'cancelled' : 'failure'
    )
  }

  async function handleFailureAction(kind: FailureActionKind, repair?: StartupRetry) {
    recordRecoveryAction(kind)
    const state = currentState.value

    switch (kind) {
      case 'restore-workspace':
        resetFailureState(state)
        currentStepIndex.value = 0
        stepStates.value[steps[0].key].status = 'processing'
        stepStates.value[steps[0].key].messageKey = 'bootstrap.init.failure.restoringWorkspace'
        stepStates.value[steps[0].key].message = t('bootstrap.init.failure.restoringWorkspace')
        await executeRuntimeInitialization()
        return
      case 'open-log':
        await openFailureLog(state)
        return
      case 'run-doctor':
        await runRuntimeDoctor(state)
        return
      case 'retry':
        if (state.startupBlocked) {
          ensureAnalyticsAttempt()
          resetRuntimeInitializationState()
          stepStates.value.python.status = 'processing'
          try {
            const result = await window.electronAPI.backendStart(true, repair)
            showRecovery(result)
            if (!result.success) {
              const step = result.runtimeFailure?.conflictReport ? 'backend' : 'python'
              currentStepIndex.value = steps.findIndex(item => item.key === step)
              markStepFailed(step, result.error || t('bootstrap.init.msg.initFailed'), result)
              return
            }
            markStepsBefore(steps.length - 1)
            currentStepIndex.value = steps.length - 1
          } catch (error) {
            markStepFailed('python', String(error), { code: 'STARTUP_BLOCKED' })
          }
          return
        }
        await handleRetry(false)
        return
      case 'rebuild-environment':
        await handleRetry(true)
        return
    }
  }

  async function openFailureLog(state: StepState) {
    const target = state.failureLogPath || runtimeFallbackLogPath.value
    if (!target) {
      message.error(
        t('bootstrap.init.failure.openLogFailed', { error: t('bootstrap.init.msg.execFailed') })
      )
      return
    }

    try {
      const result = await window.electronAPI.openFile(target)
      if (!result.success) {
        message.error(
          t('bootstrap.init.failure.openLogFailed', {
            error: result.error ?? t('bootstrap.init.msg.execFailed'),
          })
        )
      }
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error)
      message.error(t('bootstrap.init.failure.openLogFailed', { error: errorMessage }))
    }
  }

  async function runRuntimeDoctor(state: StepState) {
    state.doctorRunning = true
    try {
      const result = await window.electronAPI.checkCriticalFiles()
      state.doctorChecks = result.runtimeChecks ?? []
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error)
      message.error(t('bootstrap.init.failure.doctorFailed', { error: errorMessage }))
      state.doctorChecks = []
    } finally {
      state.doctorRunning = false
    }
  }

  async function handleLocalEnterApp(resourcesOnly = false) {
    enteringApp.value = true
    ensureAnalyticsAttempt()
    const operation = analyticsAttempt
    analyticsAttempt = null
    await finishInitializationEntry({
      operation,
      flowKind: flowKind.value,
      runtimeMode: managesBackendProcess() ? runtimeMode.value : 'unknown',
      skipped: skippedStage,
      resourcesOnly,
    })
  }

  function markStepsBefore(startIndex: number) {
    for (let index = 0; index < startIndex; index += 1) {
      markStepTakenOver(stepStates.value[steps[index].key])
    }
  }

  async function resolveStartIndex(): Promise<number> {
    const api = window.electronAPI
    const forceBackendUpdate = sessionStorage.getItem('forceBackendUpdate') === 'true'
    if (forceBackendUpdate) {
      sessionStorage.removeItem('forceBackendUpdate')
      flowKind.value = 'update'
      markStepsBefore(3)
      return 3
    }

    let autoUpdate = false
    try {
      const config = await api.loadConfig?.()
      autoUpdate = config?.Update?.IfAutoUpdate === true
    } catch {
      logger.warn('读取自动更新配置失败，执行完整初始化')
    }

    if (autoUpdate) {
      flowKind.value = 'update'
      return 0
    }

    const savedVersion = await api.getInitializedVersion?.()
    if (savedVersion === version) {
      flowKind.value = 'startup'
      markStepsBefore(steps.length - 1)
      return steps.length - 1
    }

    flowKind.value = savedVersion ? 'update' : 'first-run'
    return 0
  }

  onMounted(async () => {
    ensureAnalyticsAttempt()
    logger.info('初始化界面已加载')

    if (!managesBackendProcess()) {
      await handleLocalEnterApp()
      return
    }

    const api = window.electronAPI
    // 先接事件再补快照；首次启动和同页恢复共用这些监听。
    api.onInitializationProgress?.(handleRuntimeInitializationProgress)
    api.onBackendStatus?.(backendStatus => {
      if (backendStatus.isRunning) stepStates.value.backend.status = 'processing'
    })
    try {
      const context = await api.getRuntimeInitContext()
      if (context) {
        runtimeMode.value = context.mode
        runtimeFallbackLogPath.value = context.fallbackLogPath ?? ''
      }
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error)
      logger.error(`读取 Runtime 上下文失败: ${errorMessage}`)
      markStepFailed('python', errorMessage, {})
      return
    }

    // 初始化由主进程拥有，页面晚到时先补快照，再等待同一结果。
    const startup = await api.desktopStartupStatus?.()
    if (startup) {
      flowKind.value = startup.flowKind
      runtimeMode.value = startup.runtimeMode
      startup.progress.forEach(handleRuntimeInitializationProgress)
      const result = await api.waitDesktopStartup()
      if (disposed) return
      showRecovery(result)
      if (result && !result.success) {
        if (handleMissingRuntimeFailure(result.error || t('bootstrap.init.msg.initFailed'), result))
          return
        const failedStep = steps.find(step => step.key === result.failedStage)?.key ?? 'backend'
        currentStepIndex.value = steps.findIndex(step => step.key === failedStep)
        markStepFailed(failedStep, result.error || t('bootstrap.init.msg.initFailed'), result)
        return
      }
      markStepsBefore(steps.length - 1)
      currentStepIndex.value = steps.length - 1
      return
    }

    if (pluginBatchRepair) {
      // 在线失败后的“进入修复”只展示原操作的报告，不能挂载会自动启动后端的面板。
      const batch = (await api.pluginBatchStatus()).snapshot
      const current =
        batch.phase === 'repair' && batch.operationId === pluginBatchRepair && batch.canEnterRepair
      flowKind.value = 'startup'
      currentStepIndex.value = steps.length - 1
      markStepFailed('backend', (current && batch.message) || t('bootstrap.init.msg.initFailed'), {
        code: 'STARTUP_BLOCKED',
        retryable: !!current,
        remediation: current ? ['retry', 'open-log'] : ['open-log'],
        runtimeFailure: { conflictReport: current ? batch.report : undefined },
      })
      return
    }

    for (const stepKey of RUNTIME_TAKEOVER_STEPS) markStepTakenOver(stepStates.value[stepKey])
    if (runtimeMode.value === 'development') {
      flowKind.value = 'startup'
      markStepsBefore(steps.length - 1)
      currentStepIndex.value = steps.length - 1
      return
    }

    const startIndex = await resolveStartIndex()
    currentStepIndex.value = startIndex

    if (startIndex < steps.length - 1) {
      initializationTimer = setTimeout(() => {
        void startInitialization(startIndex)
      }, 400)
    }
  })

  onUnmounted(() => {
    disposed = true
    analyticsAttempt = null
    if (initializationTimer) clearTimeout(initializationTimer)

    const api = window.electronAPI
    api.removeInitializationProgressListener?.()
    api.removeBackendStatusListener?.()
  })

  return {
    currentStep,
    startupPlan,
    respondStartupPlan,
    failureProps,
    flowKind,
    handleBackendComplete,
    handleBackendError,
    handleBackendRecoveryAction,
    handleBackendStatusChange,
    handleFailureAction,
    handleRuntimeUpdated,
    handleSkip,
    handleLocalEnterApp,
    hasFailed,
    isBackendStep,
    runtimeMode,
    launchSteps,
    statusDetails,
    statusHint,
    statusProgress,
    statusTitle,
  }
}
