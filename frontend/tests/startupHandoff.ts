import { tmpdir } from 'node:os'
import { onTestFinished, vi } from 'vite-plus/test'
import type { RuntimeRunResult } from '../electron/services/runtime/client'
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'
import AdmZip from 'adm-zip'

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
      requirements: [packageName],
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

export function withOperationLease<T>(run: (assertHeld: () => void) => Promise<T>) {
  return run(vi.fn())
}

export function startupFixture() {
  const root = fs.mkdtempSync(path.join(tmpdir(), 'mas-handoff-'))
  onTestFinished(() => fs.rmSync(root, { recursive: true, force: true }))
  const active = path.join(root, 'runtime-state/operations/active.json')
  fs.mkdirSync(path.dirname(active), { recursive: true })
  return {
    root,
    active,
    config: { mode: 'managed' as const, runtimePath: null, appRoot: root, dataRoot: root },
    read: () => JSON.parse(fs.readFileSync(active, 'utf8')),
    backend: {
      startForHandoff: vi.fn(async () => ({ success: true })),
      stopBackend: vi.fn(async () => ({ success: true })),
      activateAfterHandoff: vi.fn(async () => {}),
    },
  }
}

export function writeBackupArchive(
  root: string,
  operationId: string,
  registryYaml = 'order: []\ndata: {}\n'
) {
  const archivePath = `backup/AUTO-MAS-op-${operationId}.zip`
  const fullPath = path.join(root, archivePath)
  fs.mkdirSync(path.dirname(fullPath), { recursive: true })
  const zip = new AdmZip()
  zip.addFile('config/plugin_registry.yaml', Buffer.from(registryYaml, 'utf8'))
  const bytes = zip.toBuffer()
  fs.writeFileSync(fullPath, bytes)
  return {
    backupId: operationId,
    archivePath,
    archiveSha256: 'sha256:' + createHash('sha256').update(bytes).digest('hex'),
  }
}

export function createHandoffRuntime<T extends Record<string, unknown>>(overrides: T) {
  return {
    withOperationLease,
    ...overrides,
  }
}

export function successFor(
  operationId: string,
  details: Record<string, unknown> = {}
): RuntimeRunResult {
  const run = success(details)
  run.hello.operationId = run.result.operationId = operationId
  return run
}

export function firstRunBackupReceipt() {
  return {
    executor: 'none',
    verifiedAtStop: 'not_needed',
    directories: ['config', 'data', 'history'],
    backupId: null,
    archivePath: null,
    archiveSha256: null,
    completedAt: null,
    restoreRequiredBeforeConfigLoad: false,
  }
}

export function preservedPair(operationId: string) {
  return {
    venvDir: `runtime/previous/${operationId}/venv`,
    sourceDir: `runtime/previous/${operationId}/repo`,
  }
}

export function success(details: Record<string, unknown> = {}): RuntimeRunResult {
  const common = {
    operationId: id,
    sequence: 1,
    timestamp: new Date().toISOString(),
    protocol: 1,
  }
  return {
    success: true,
    exitCode: 0,
    code: 'OK',
    protocolErrors: [],
    signal: null,
    argv: [],
    durationMs: 1,
    stderr: '',
    events: [],
    warnings: [],
    errors: [],
    recentLogs: [],
    logs: {},
    hello: {
      ...common,
      type: 'hello',
      command: 'operation',
      runtimeVersion: 'test',
      capabilities: ['operation.handoff.v1'],
    },
    result: {
      ...common,
      type: 'result',
      success: true,
      code: 'OK',
      stage: 'operation',
      status: 'succeeded',
      message: '',
      retryable: false,
      remediation: [],
      details,
    },
  }
}
