/** SDK 主进程入口较重；不启用遥测时无需在首个窗口出现前加载它。 */
export function loadMainSentry(): typeof import('@sentry/electron/main') {
  // 保留同步初始化：启动时启用遥测的路径仍在 Electron ready 前完成注册。
  return require('@sentry/electron/main') as typeof import('@sentry/electron/main')
}
