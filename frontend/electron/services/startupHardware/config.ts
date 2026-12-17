import { captureStartupHostFailure } from '../sentry'
import { StartupHardwareLog } from './localLog'
import { app } from 'electron'
import path from 'node:path'
import { getBackendOwnership, isPackagedApplication } from '../instanceConfig'
import { getAppRoot } from '../environmentService'
import { resolveRuntimeDirectories } from '../runtime/launchConfig'
import type { ProbeConfig } from './monitor'

let log: StartupHardwareLog | undefined
export function flushStartupHardwareLog() {
  return log?.drain()
}
export function startupProbeConfig(): ProbeConfig {
  const install = path.dirname(app.getPath('exe'))
  const owned = getBackendOwnership() === 'owned'
  const config = resolveRuntimeDirectories(getAppRoot())
  const { appRoot: root, dataRoot: data } = config
  const repo = config.repo ?? path.join(root, 'repo')
  const runtime = path.join(root, 'runtime')
  const directories = [
    install,
    repo,
    path.join(runtime, 'cache', 'uv'),
    path.join(runtime, 'environment', 'python'),
    config.mode === 'managed' || config.reuseManagedEnvironment
      ? path.join(runtime, 'environment', 'venv')
      : path.join(repo, '.venv'),
    app.getPath('temp'),
    path.join(data, 'temp'),
    path.join(runtime, 'cache', 'build'),
    path.join(runtime, 'cache', 'downloads'),
  ]
  if (!owned) for (const index of [1, 2, 3, 4, 6, 7, 8]) directories[index] = ''
  return {
    log: (log ??= new StartupHardwareLog(path.join(data, 'debug'))),
    reportHostFailure: captureStartupHostFailure,
    graphics: () => app.getGPUInfo('basic'),
    executable:
      process.platform !== 'win32'
        ? undefined
        : !isPackagedApplication()
          ? path.join(__dirname, '..', '..', 'startup-probe.exe')
          : path.join(
              process.resourcesPath,
              'app.asar.unpacked',
              'dist-electron',
              'startup-probe.exe'
            ),
    directories,
    scope: owned ? 'managed' : 'desktop',
    acceleration: app.isHardwareAccelerationEnabled() ? 'yes' : 'no',
  }
}
