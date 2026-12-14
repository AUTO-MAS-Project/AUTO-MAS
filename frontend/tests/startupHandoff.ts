import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'

/** 每次从 T01 共享样例读取独立副本，避免不同测试修改同一份交接记录。 */
export function handoffFixture(
  name:
    | 'online-batch-success'
    | 'interrupted-handoff'
    | 'startup-handoff-success'
    | 'unsolvable'
    | 'query-incomplete'
) {
  return JSON.parse(
    fs.readFileSync(
      new URL(`../../docs/fixtures/operation-handoff/${name}.json`, import.meta.url),
      'utf8'
    )
  )
}

export const id = handoffFixture('online-batch-success').operationId
const release = handoffFixture('startup-handoff-success')
export const installedVersion = release.target.appVersion as string
export const originVersion = release.target.originAppVersion as string
export const installedCommit = release.target.targetSourceCommit as string
export const installedSdk = release.target.sdkVersion as string
export const installedPython = release.target.pythonVersion as string
export const nativeLock = fs.readFileSync(
  new URL('../../docs/fixtures/operation-handoff/native.uv.lock', import.meta.url),
  'utf8'
)
export const sha256 = (bytes: string) => createHash('sha256').update(bytes).digest('hex')

/** A→B 等待接管，随后用户独立安装了 C。原记录与 C 的预置使用不同操作编号。 */
export function pendingEarlierUpgrade() {
  const pending = handoffFixture('interrupted-handoff').cases.fullUpgradeInstalledTakeover.record
  Object.assign(pending.target, {
    appVersion: 'v5.9.1',
    sdkVersion: '5.9.1',
    originAppVersion: originVersion,
    lastSuccessfulAppVersion: originVersion,
  })
  pending.baseline.appVersion = originVersion
  pending.processHandoff = handoffFixture('online-batch-success').processHandoff
  pending.userDecisions = { confirmedAt: '2026-12-07T02:05:00Z', confirmedUninstalls: ['obsolete'] }
  return pending
}

export function writeReleasePreset(root: string) {
  const preset = 'resources/preset/'
  fs.mkdirSync(path.join(root, preset), { recursive: true })
  const platform = release.target.platform as string
  const packageName = 'auto-mas-maa-adapter'
  const lock = nativeLock
  const files = {
    'AUTO-MAS.exe': 'frontend',
    'resources/auto-mas-runtime.exe': 'runtime',
    [preset + 'native.uv.lock']: lock,
    [preset + 'version-plugins.json']: JSON.stringify({
      schema: 1,
      targetVersion: installedVersion,
      presets: [{ packageName, pluginName: 'maa' }],
    }),
    [preset + 'solver-input.json']: JSON.stringify({
      schemaVersion: 1,
      operationId: id,
      sdkPinnedPackages: [packageName],
      hostDependencies: [`auto-mas-core==${installedSdk}`],
      target: {
        appVersion: installedVersion,
        targetSourceCommit: installedCommit,
        sdkVersion: installedSdk,
        pythonVersion: installedPython,
        platform,
      },
    }),
    [preset + 'evidence.json']: JSON.stringify({
      operationId: id,
      outcome: 'solved',
      lockSha256: sha256(lock),
      solverInputDigest: 'sha256:' + sha256('input'),
    }),
  }
  for (const [name, bytes] of Object.entries(files)) fs.writeFileSync(path.join(root, name), bytes)
  const receipt = JSON.stringify({
    schemaVersion: 1,
    appVersion: installedVersion,
    runtimeVersion: '0.1.32',
    sourceCommit: installedCommit,
    sdkVersion: installedSdk,
    pythonVersion: installedPython,
    platform,
    sha256: Object.fromEntries(Object.entries(files).map(([name, bytes]) => [name, sha256(bytes)])),
    wheels: [
      {
        package: packageName,
        version: '0.1.4',
        filename: 'auto_mas_maa_adapter-0.1.4-py3-none-any.whl',
        sha256: 'd11bb61c50b9a120bcc67b90f6873a38125f37a18d7c19d7e4b93b3fc85e3500',
      },
    ],
  })
  fs.writeFileSync(path.join(root, preset, 'release.json'), receipt)
  fs.writeFileSync(
    path.join(root, '.auto-mas-version'),
    installedVersion.slice(1) + '\r\n' + sha256(receipt)
  )
  return { lockSha256: sha256(lock), platform }
}
