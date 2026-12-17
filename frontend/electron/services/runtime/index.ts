/**
 * AUTO-MAS Runtime 客户端 - 统一导出
 *
 * 只转发实际被外部引用的符号；内部实现细节请从具体模块（client / protocol / launchConfig 等）
 * 直接导入，避免这个 barrel 再次膨胀。
 *
 * 使用示例：
 *
 * ```typescript
 * import { createRuntimeClient } from './runtime'
 *
 * // 遥测开关（AUTO_MAS_TELEMETRY）由 createRuntimeClient 统一注入，不需要调用方自己判断；
 * // 显式传 env 仍可覆盖它。
 * const client = createRuntimeClient({ runtimePath, appRoot })
 *
 * const outcome = await client.run(['doctor'], {
 *   onProgress: event => console.log(event.stage, event.status, event.message),
 * })
 * ```
 */

export {
  RuntimeClient,
  type RuntimeRunControl,
  type RuntimeRunOptions,
  type RuntimeRunResult,
  type RuntimeSolverInput,
  type RuntimeSolverSource,
  type RuntimeSuperviseHandle,
  createCommandId,
  formatStartupLogs,
  readRuntimeBaseUrl,
} from './client'

export {
  RUNTIME_BACKUP_SUFFIX,
  RUNTIME_EXECUTABLE_NAME,
  RUNTIME_EXE_ENV,
  RUNTIME_MODE_ENV,
  type RuntimeLaunchMode,
  type RuntimeLaunchConfig,
  recoverRuntimeBackup,
  resolveRuntimeLaunchConfig,
  resolveRuntimeLaunchMode,
  resolveRuntimeLaunchModeDetail,
} from './launchConfig'

export { type CreateRuntimeClientOptions, createRuntimeClient } from './runtimeClientFactory'
export {
  type SolverInputPreview,
  type ReleaseMetadata,
  readReleaseMetadata,
  readSolverInputPreview,
  resolveSolverPython,
  solvePluginPreview,
} from './solverInputPreview'

export {
  RUNTIME_CLIENT_ERROR_DEFINITIONS,
  type RuntimeEvent,
  type RuntimeLogEvent,
  type RuntimeRemediation,
  type RuntimeStage,
  isRuntimeClientError,
} from './protocol'
