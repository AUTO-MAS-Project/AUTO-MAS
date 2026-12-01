/** 应用数据根目录定位。 */
import * as path from 'path'
import { app } from 'electron'
import {
  getBackendOwnership,
  getDeveloperBackendRepo,
  isDevelopmentEnvironment,
  usesMacBackend,
} from './instanceConfig'

/** 源码与工作树可复用的 Python 环境独立于桌面数据目录。 */
export function getMacBackendPaths(): { source: string; python: string } {
  const source = getDeveloperBackendRepo() ?? path.dirname(app.getAppPath())
  return {
    source,
    python: path.resolve(source, process.env.UV_PROJECT_ENVIRONMENT || '.venv', 'bin', 'python'),
  }
}

export function getAppRoot(): string {
  if (usesMacBackend() && getBackendOwnership() === 'owned') return app.getPath('userData')
  const developerRepo = getDeveloperBackendRepo()
  if (developerRepo) return developerRepo
  if (!app) return process.cwd()
  return isDevelopmentEnvironment()
    ? path.dirname(app.getAppPath())
    : path.dirname(app.getPath('exe'))
}
