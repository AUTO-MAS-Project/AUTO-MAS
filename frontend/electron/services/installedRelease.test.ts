import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, expect, it } from 'vite-plus/test'
import { inspectInstalledRelease, verifyInstalledCandidate } from './installedRelease'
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
    'resources/preset/native.uv.lock',
    'resources/preset/solver-input.json',
    'resources/preset/evidence.json',
    'resources/preset/version-plugins.json',
  ]) {
    put(name, name)
    sha256[name] = hash(name)
  }
  put('resources/preset/release.json', JSON.stringify({ ...release, sha256 }))
})
afterEach(() => rmSync(root, { recursive: true, force: true }))

it('新装无起点，直接覆盖保留实际补装区间，降级不进入准备', async () => {
  expect(await inspectInstalledRelease(root, target)).toMatchObject({
    kind: 'prepare',
    origin: undefined,
  })
  expect(await inspectInstalledRelease(root, target, origin)).toMatchObject({
    kind: 'prepare',
    origin,
    target,
  })
  await expect(inspectInstalledRelease(root, origin, target)).rejects.toThrow('低于')
})

it('安装记录要求预置锁时，缺清单不能按旧版放行', async () => {
  put('.auto-mas-version', target + '\n' + hash('expected'))
  rmSync(join(root, 'resources/preset/release.json'))
  await expect(inspectInstalledRelease(root, target, origin)).rejects.toThrow('缺少')
})

it.each(['AUTO-MAS.exe', 'resources/auto-mas-runtime.exe', 'resources/preset/native.uv.lock'])(
  '拒绝被替换的 %s',
  async name => {
    put(name, 'damaged')
    await expect(inspectInstalledRelease(root, target, origin)).rejects.toThrow('损坏')
  }
)

it('交接候选必须绑定用户锁、操作号和 Runtime 重验摘要', async () => {
  put(lock, 'user')
  writeFileSync(activeManifest(root), JSON.stringify(record))
  const plan = await inspectInstalledRelease(root, target, origin)
  if (plan.kind !== 'handoff') throw new Error('未识别待接管操作')
  expect(plan).toMatchObject({ operationId: id, origin, target, lockSha256: hash('user') })
  const client = {
    verifyCandidate: async () => ({
      success: true,
      result: {
        details: {
          verified: true,
          operationId: id,
          lockSha256: hash('user'),
          candidateDigest: 'different',
        },
      },
    }),
  }
  await expect(
    verifyInstalledCandidate(
      client as unknown as Parameters<typeof verifyInstalledCandidate>[0],
      plan
    )
  ).rejects.toThrow('候选核验失败')
  put(lock, 'other')
  await expect(inspectInstalledRelease(root, target, origin)).rejects.toThrow('不一致')
})
