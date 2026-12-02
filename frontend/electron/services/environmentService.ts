/** 应用数据根目录定位。 */
import * as path from 'path'
import { app } from 'electron'
import {
  getDeveloperBackendRepo,
  getMacSourceDataRoot,
  isDevelopmentEnvironment,
} from './instanceConfig'

export function getAppRoot(): string {
  const profile = getMacSourceDataRoot()
  if (profile) return profile
  const developerRepo = getDeveloperBackendRepo()
  if (developerRepo) return developerRepo
  if (!app) return process.cwd()
  return isDevelopmentEnvironment()
    ? path.dirname(app.getAppPath())
    : path.dirname(app.getPath('exe'))
}
