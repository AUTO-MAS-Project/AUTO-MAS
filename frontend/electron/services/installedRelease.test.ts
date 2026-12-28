import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, expect, it } from 'vite-plus/test'
import { hasStartupOperation } from './startupOperation'
import { installBlockMessage } from './installGuard'
import { inspectInstalledRelease, consumeInstallFailure } from './installedRelease'
import { activeManifest } from './operationHandoffService'

let root: string
const id = '01K9T1S000B2C3D4E5F6G7H8J9'
const origin = 'v5.9.0'
const target = 'v5.10.0-beta.2'
const release = {
  schemaVersion: 1,
  appVersion: target,
  platform: 'win32-x64',
  sdkVersion: '5.10.0b2',
  pythonVersion: '3.12.13',
  sourceCommit: '1'.repeat(40),
}
const hash = (text: string) => createHash('sha256').update(text).digest('hex')
const lock = 'runtime-state/operations/' + id + '/native.uv.lock'
const record = {
  schemaVersion: 1,
  handoffProtocol: 1,
  kind: 'full_upgrade',
  status: 'waiting_handoff',
  stage: 'handoff_pending',
  operationId: id,
  target: { ...release, originAppVersion: origin },
  baseline: { appVersion: origin },
  lock: { path: lock, sha256: hash('user'), preservedVerbatim: true },
  candidate: {
    venvDir: 'runtime/candidates/' + id + '/venv',
    candidateDigest: 'sha256:' + hash('candidate'),
  },
}
function put(name: string, content: string) {
  const file = join(root, name)
  mkdirSync(dirname(file), { recursive: true })
  writeFileSync(file, content)
}
beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), 'mas-t12-'))
  const sha256: Record<string, string> = {}
  for (const name of [
    'AUTO-MAS.exe',
    'resources/auto-mas-runtime.exe',
    'resources/preset/solver-input.json',
    'resources/preset/version-plugins.json',
  ]) {
    put(name, name)
    sha256[name] = hash(name)
  }
  const manifest = JSON.stringify({ ...release, sha256 })
  put('resources/preset/release.json', manifest)
  put('.auto-mas-version', target + '\n' + hash(manifest))
})
afterEach(() => rmSync(root, { recursive: true, force: true }))

const upgrade = { version: target, initializedVersion: origin }

function pending() {
  put(lock, 'user')
  mkdirSync(join(root, record.candidate.venvDir), { recursive: true })
  writeFileSync(activeManifest(root), JSON.stringify(record))
}

it('新装与直接覆盖按实际版本准备，降级或安装版本不一致仍阻断', async () => {
  expect(await installBlockMessage(root, { version: target })).toBeNull()
  expect(await installBlockMessage(root, upgrade)).toBeNull()
  await expect(inspectInstalledRelease(root, origin, target)).rejects.toThrow('低于')
  put('.auto-mas-version', origin + '\nlegacy')
  expect(await installBlockMessage(root, upgrade)).toContain('不一致')
})

it('安装记录要求预置清单时，清单损坏或缺失不能按旧版放行', async () => {
  put('resources/preset/release.json', '{}')
  expect(await installBlockMessage(root, upgrade)).toContain('摘要不一致')
  rmSync(join(root, 'resources/preset/release.json'))
  expect(await installBlockMessage(root, upgrade)).toContain('缺少')
})

it('Runtime 已自行更新但初始化未完成，重启仍能继续准备', async () => {
  put('resources/auto-mas-runtime.exe', 'newer runtime')
  expect(await installBlockMessage(root, upgrade)).toBeNull()
})

it.each(['version-plugins.json', 'solver-input.json'])(
  '发行预置文件 %s 损坏或缺失时提示重装，不暴露磁盘路径',
  async name => {
    const path = 'resources/preset/' + name
    put(path, 'damaged')
    expect(await installBlockMessage(root, upgrade)).toContain('安装文件缺失或损坏')
    rmSync(join(root, path))
    const message = await installBlockMessage(root, upgrade)
    expect(message).toContain('安装文件缺失或损坏')
    expect(message).not.toContain(root)
  }
)

it('只有匹配的待接管记录才阻止旧启动流程，Runtime 自更新不影响交接', async () => {
  pending()
  put('resources/auto-mas-runtime.exe', 'newer runtime')
  expect(await installBlockMessage(root, upgrade)).toContain('待接管')
})

it('直接安装旧格式包时不接管残留的操作，也不使用遗留的预置清单', async () => {
  pending()
  put('.auto-mas-version', target + '\nlegacy')
  expect(await installBlockMessage(root, upgrade)).toBeNull()
  expect(readFileSync(activeManifest(root), 'utf8')).toBe(JSON.stringify(record))
})

it.each([
  ['目标版本失配', { target: { ...record.target, appVersion: origin } }],
  ['升级起点失配', { baseline: { appVersion: target } }],
  ['目标提交失配', { target: { ...record.target, targetSourceCommit: '2'.repeat(40) } }],
  ['候选目录失配', { candidate: { ...record.candidate, venvDir: '../other' } }],
  ['候选摘要无效', { candidate: { ...record.candidate, candidateDigest: 'invalid' } }],
  ['操作编号无效', { operationId: '../other' }],
  ['缺少锁记录', { lock: undefined }],
] as const)('%s 时按安装版本准备，保留原记录与候选', async (_, changes) => {
  pending()
  const original = JSON.stringify({ ...record, ...changes })
  writeFileSync(activeManifest(root), original)
  expect(await installBlockMessage(root, upgrade)).toBeNull()
  expect(readFileSync(activeManifest(root), 'utf8')).toBe(original)
  expect(readFileSync(join(root, lock), 'utf8')).toBe('user')
})

it('用户锁失配、缺失或候选丢失时放弃复用，不能用随包锁代替', async () => {
  pending()
  put(lock, 'other')
  expect(await installBlockMessage(root, upgrade)).toBeNull()
  rmSync(join(root, lock))
  expect(await installBlockMessage(root, upgrade)).toBeNull()
  put(lock, 'user')
  rmSync(join(root, record.candidate.venvDir), { recursive: true })
  expect(await installBlockMessage(root, upgrade)).toBeNull()
})

it('无法识别的操作协议仍须保留并阻断', async () => {
  pending()
  const original = JSON.stringify({ ...record, handoffProtocol: 99 })
  writeFileSync(activeManifest(root), original)
  expect(await installBlockMessage(root, upgrade)).toContain('无法识别')
  expect(readFileSync(activeManifest(root), 'utf8')).toBe(original)
})

it('只消费与现役版本、操作编号匹配的安装失败回执', async () => {
  const note = {
    stage: 'version_check',
    success: false,
    targetVersion: origin,
    installedVersion: target,
    operationId: id,
  }
  const name = '.auto-mas-install-' + id + '.json'
  put(name, JSON.stringify(note))
  expect(await consumeInstallFailure(root, target)).toBe(false)
  expect(await consumeInstallFailure(root, origin, id)).toBe(false)
  expect(await consumeInstallFailure(root, target, id)).toBe(true)
  expect(await consumeInstallFailure(root, target, id)).toBe(false)
  put('.auto-mas-install-manual.json', JSON.stringify({ ...note, operationId: null }))
  expect(await consumeInstallFailure(root, target)).toBe(true)
})

it('安装后启动失败仅由对应操作消费一次，独立于版本复核', async () => {
  put(
    '.auto-mas-install-' + id + '.json',
    JSON.stringify({ operationId: id, stage: 'launch', success: false, reason: 'local' })
  )
  expect(await consumeInstallFailure(root, target)).toBe(false)
  expect(await consumeInstallFailure(root, origin, id, target)).toBe(false)
  expect(await consumeInstallFailure(root, target, id, target)).toBe('launch')
  expect(await consumeInstallFailure(root, target, id)).toBe(false)
})

it('托管发行包缺标记仍进入接管校验，未打包开发目录保留原路径', () => {
  const empty = join(root, 'unmarked')
  mkdirSync(empty)
  expect(hasStartupOperation(empty, true)).toBe(true)
  expect(hasStartupOperation(empty, false)).toBe(false)
})
