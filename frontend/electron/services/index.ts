/**
 * 初始化服务 - 统一导出
 *
 * 目前仅导出 `InitializationService`：其余服务要么由调用方直接按路径导入
 * （见 `electron/ipc/*`），要么已经并入 runtime 子目录，无需在此转发。
 *
 * 使用示例:
 *
 * ```typescript
 * import { InitializationService } from './services'
 *
 * const initService = new InitializationService(appRoot)
 *
 * const result = await initService.initialize((progress) => {
 *   console.log(`[${progress.stage}] ${progress.message} - ${progress.progress}%`)
 * })
 * ```
 */

// 初始化总流程服务
export { InitializationService } from './initializationService'
