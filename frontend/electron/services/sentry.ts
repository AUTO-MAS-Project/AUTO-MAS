import {
  isStartupUploadAllowed,
  startupAttempt,
  type StartupAttempt,
} from './startupHardware/monitor'
import { allowedFields } from './startupHardware/summary'
import type { Event as SentryEvent } from '@sentry/electron/main'
import { app } from 'electron'

import { isDevelopmentEnvironment } from './instanceConfig'
import { sanitizeMainSentryEvent } from './sentryPrivacy'
import { loadMainSentry } from './sentrySdk'
import type { RendererCrashDetails, RendererReloadResult } from '../rendererCrashRecovery'

const SENTRY_DSN =
  'https://6ad15803ac77e44f24f46f2dfa599def@o4511881138733056.ingest.us.sentry.io/4511902510678016'
const processStartedAt = performance.now()

type MetricAttributes = Record<string, string | number | boolean>

type MainSentry = ReturnType<typeof loadMainSentry>
let sentry: MainSentry | undefined
let sentryStarted = false
let telemetryGeneration = 0

const enabledSentry = () =>
  sentry?.getClient()?.getOptions().enabled === true ? sentry : undefined

function isStartupFailure(event: SentryEvent) {
  const outcome = event.tags?.renderer_recovery_outcome
  if (outcome !== undefined) return outcome === 'failure' && event.level === 'error'
  return Boolean(
    event.exception?.values?.length ||
    (event.level === 'fatal' && event.tags?.renderer_gone_reason) ||
    (event.level === 'error' && event.tags?.startup_failure)
  )
}

function recentResources(active?: StartupAttempt) {
  const fields = active?.snapshot(true)
  if (fields?.coverage === 'sampled' && ['<1s', '1-5s', '5-15s'].includes(fields.sample_age))
    return allowedFields(fields)
}

// hint 只在本进程的 SDK 内传递，渲染进程传入的事件无法构造这个实例。
class StartupFailureCapture {
  readonly sentryGeneration = telemetryGeneration
  readonly generation: number | null
  readonly resources: ReturnType<typeof recentResources>
  constructor(active?: StartupAttempt) {
    this.generation = active?.generation ?? null
    this.resources = recentResources(active)
  }
}

function captureMainEvent(sdk: MainSentry, event: SentryEvent) {
  const hint = isStartupFailure(event)
    ? { data: { startupFailure: new StartupFailureCapture(startupAttempt()) } }
    : undefined
  sdk.captureEvent(event, hint)
}

const startSentry = (sdk: MainSentry) => {
  if (isDevelopmentEnvironment()) return

  sdk.init({
    dsn: SENTRY_DSN,
    release: `auto-mas@${app.getVersion()}`,
    environment: 'production',
    sendDefaultPii: false,
    includeLocalVariables: false,
    serverName: 'AUTO-MAS',
    attachScreenshot: false,
    enableRendererProfiling: false,
    // 显式建立 enabled，避免下面的开关判断依赖 SDK 默认值。
    enabled: true,
    // Minidump 以附件形式上传，附件在 beforeSend 之后才拼进 envelope，
    // 脱敏钩子够不到；而 Windows minidump 含完整命令行与环境变量块，故整体禁用。
    integrations: defaultIntegrations =>
      defaultIntegrations.filter(
        integration => integration.name !== 'Console' && !/minidump/i.test(integration.name)
      ),
    tracesSampleRate: 0.05,
    beforeSend(event, hint) {
      const clean = sanitizeMainSentryEvent(event)
      if (clean.contexts) delete clean.contexts.startup_resources
      if (!isStartupFailure(event)) return clean
      const failure: unknown = hint.data?.startupFailure
      let resources: ReturnType<typeof recentResources>
      if (failure instanceof StartupFailureCapture) {
        if (
          !enabledSentry() ||
          failure.sentryGeneration !== telemetryGeneration ||
          (failure.generation !== null && !isStartupUploadAllowed(failure.generation))
        )
          return null
        resources = failure.resources
      } else {
        const active = startupAttempt()
        const captured = (event.timestamp ?? 0) * 1000
        if (active && captured >= active.wallStart && captured <= Date.now())
          resources = recentResources(active)
      }
      if (resources) clean.contexts = { ...clean.contexts, startup_resources: resources }
      return clean
    },
    beforeSendTransaction: sanitizeMainSentryEvent,
  })
  sdk.setTag('component', 'electron-main')
  sentryStarted = true
}

export const setMainTelemetryEnabled = (enabled: boolean) => {
  if (isDevelopmentEnvironment() || (!enabled && !sentry)) return

  const sdk = (sentry ??= loadMainSentry())
  const client = sdk.getClient()
  if (client && client.getOptions().enabled !== enabled) telemetryGeneration++
  if (!enabled) {
    if (client) client.getOptions().enabled = false
    return
  }

  if (client) {
    client.getOptions().enabled = true
  } else if (!sentryStarted) {
    startSentry(sdk)
  }
}

export const configureMainSentry = (enabled: boolean) => {
  setMainTelemetryEnabled(enabled)
}

export const recordMainCount = (name: string, attributes: MetricAttributes, value = 1) => {
  const sdk = enabledSentry()
  if (!sdk) return

  try {
    sdk.metrics.count(name, value, { attributes })
  } catch {
    // 遥测失败不能影响主流程。
  }
}

export const recordMainDuration = (
  name: string,
  durationMs: number,
  attributes: MetricAttributes
) => {
  const sdk = enabledSentry()
  if (!sdk) return

  try {
    sdk.metrics.distribution(name, durationMs, {
      unit: 'millisecond',
      attributes,
    })
  } catch {
    // 遥测失败不能影响主流程。
  }
}

export const observeMainOperation = <T>(
  name: string,
  op: string,
  attributes: MetricAttributes,
  callback: () => Promise<T>
): Promise<T> => {
  const sdk = enabledSentry()
  if (!sdk) return callback()
  return sdk.startSpan({ name, op, attributes }, callback)
}

/** Runtime 无法自行上报的桌面准备失败，只使用初始化策略已验证的阶段和错误码。 */
export function captureStartupHostFailure(stage: string, code: string) {
  const sdk = enabledSentry()
  if (!sdk || !startupAttempt()) return
  try {
    captureMainEvent(sdk, {
      message: '桌面启动准备失败',
      level: 'error',
      tags: { component: 'electron-main', startup_failure: stage, known_code: code },
      fingerprint: ['desktop-startup', stage, code],
    })
  } catch {
    /* 不影响原有错误展示。 */
  }
}

export const recordMainStartup = () => {
  recordMainDuration('auto_mas.app.startup.duration', performance.now() - processStartedAt, {
    component: 'electron-main',
  })
}

/**
 * 上报渲染进程崩溃。
 *
 * Minidump 集成在上面被整体过滤掉了（Windows minidump 含完整命令行与环境变量块，
 * 且附件拼进 envelope 的时机在 beforeSend 之后，脱敏钩子够不到），所以渲染进程
 * 崩溃不会自动进 Sentry。这里补一条只带 reason/exitCode 的结构化事件。
 */
export const captureMainRendererCrash = (details: RendererCrashDetails) => {
  const sdk = enabledSentry()
  if (!sdk) return

  try {
    captureMainEvent(sdk, {
      message: `渲染进程退出: ${details.reason}`,
      level: 'fatal',
      tags: {
        component: 'electron-main',
        renderer_gone_reason: details.reason,
        renderer_recovery_action: details.action,
      },
      extra: {
        exitCode: details.exitCode,
        crashCount: details.crashCount,
      },
    })
  } catch {
    // 遥测失败不能影响恢复流程。
  }
}

/** 与重载开始时的采集代次绑定，关闭再开启也不补报旧尝试。 */
export const beginMainRendererReload = (details: RendererCrashDetails) => {
  const sdk = enabledSentry()
  const client = sdk?.getClient()
  const generation = telemetryGeneration
  return (result: RendererReloadResult) => {
    if (!sdk || !client || client !== sdk.getClient() || generation !== telemetryGeneration) return
    if (!enabledSentry()) return
    try {
      captureMainEvent(sdk, {
        message: `渲染进程重载结果: ${result.outcome}`,
        level:
          result.outcome === 'failure'
            ? 'error'
            : result.outcome === 'unknown'
              ? 'warning'
              : 'info',
        tags: {
          component: 'electron-main',
          renderer_gone_reason: details.reason,
          renderer_recovery_action: details.action,
          renderer_recovery_outcome: result.outcome,
          renderer_recovery_result: result.resultKind,
        },
        extra: {
          exitCode: details.exitCode,
          crashCount: details.crashCount,
          durationMs: Math.round(result.durationMs),
          loadErrorCode: result.loadErrorCode,
        },
      })
    } catch {
      // 遥测失败不能影响恢复流程。
    }
  }
}
