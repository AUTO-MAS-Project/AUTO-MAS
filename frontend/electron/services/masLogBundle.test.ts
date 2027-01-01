import {
  link,
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  rm,
  symlink,
  truncate,
  writeFile,
} from 'node:fs/promises'
import { homedir, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, expect, it } from 'vite-plus/test'
import AdmZip = require('adm-zip')
import { writeMasLogBundle } from './masLogBundle'

const roots: string[] = []
async function fixture() {
  const root = await mkdtemp(join(tmpdir(), 'mas-settings-logs-'))
  roots.push(root)
  return {
    application: join(root, 'app'),
    runtime: join(root, 'runtime'),
    path: join(root, 'logs.zip'),
  }
}

async function put(root: string, name: string, bytes: string | Buffer): Promise<string> {
  const target = join(root, name)
  await mkdir(dirname(target), { recursive: true })
  await writeFile(target, bytes)
  return target
}

async function inspect(path: string) {
  return new AdmZip(await readFile(path))
}

afterEach(async () => {
  for (const root of roots.splice(0)) await rm(root, { recursive: true, force: true })
})

it('脱敏应用、分身和单独 Runtime 根目录中的日志与轮转，不收未登记的内容', async () => {
  const { application, runtime, path } = await fixture()
  const appRotation = 'app.2026-12-16_10-20-30_000001.log'
  const rotated = new AdmZip()
  rotated.addFile(appRotation, Buffer.from('application rotation password="old local fixture"\n'))
  await put(application, 'debug/' + appRotation + '.zip', rotated.toBuffer())
  const admitted = [
    [application, 'app.log', '应用启动 token="fixture app value"', '应用启动 token="***"'],
    [
      application,
      'frontend.old.log',
      'old frontend authorization="Bearer fixture-auth"',
      'old frontend authorization="***"',
    ],
    [
      application,
      'frontend-lifecycle.log.1',
      'Electron preflight secret=fixture-front',
      'Electron preflight secret=***',
    ],
    [
      application,
      'startup-hardware.log.1',
      'startup hardware cookie=fixture-startup',
      'startup hardware cookie=***',
    ],
    [
      application,
      'desktop-session/executor-start.LOG.4',
      'worker handshake password=fixture-worker',
      'worker handshake password=***',
    ],
    [
      application,
      'desktop-session/lifecycle.log',
      'session settled api_key=fixture-session',
      'session settled api_key=***',
    ],
    [
      application,
      'desktop-session/host.log',
      'repair accepted user_name="fixture user name"',
      'repair accepted user_name="***"',
    ],
    [
      application,
      'desktop-session/control.log.2',
      'control event token=fixture-control',
      'control event token=***',
    ],
    [
      runtime,
      'runtime/backend-supervise-attempt-20261216.001.log',
      'Runtime attempt token=fixture-runtime',
      'Runtime attempt token=***',
    ],
    [
      runtime,
      'runtime/operation baseline-digest-20261230.log',
      'Runtime operation failed: INTERNAL_ERROR',
      'Runtime operation failed: INTERNAL_ERROR',
    ],
    [
      runtime,
      'runtime/candidate prepare-20261230.001.log',
      'Runtime candidate preparation failed',
      'Runtime candidate preparation failed',
    ],
    [runtime, 'runtime/m5.log', 'managed backend secret=fixture-m5', 'managed backend secret=***'],
  ] as const
  for (const [root, name, content] of admitted) {
    await put(root, 'debug/' + name, content + '\n')
  }
  await put(application, 'debug/frontend.log', homedir() + '/fixture\n')
  await put(application, 'debug/runtime/m5.log', 'wrong Runtime root token=fixture-old')
  await put(runtime, 'debug/frontend.log', 'outside the Runtime subdirectory')
  await put(runtime, 'debug/runtime/operation lease-20261230.log', 'not a startup diagnostic')
  await put(runtime, 'debug/runtime/candidate unknown-20261230.log', 'unregistered candidate')
  await put(application, 'debug/login.env', 'sensitive non-log data')
  await put(application, 'debug/desktop-session/host.lock', 'not a log')
  await put(application, 'debug/desktop-session/crash.dmp', 'not a log')
  await put(application, 'debug/desktop-session/pending_reboot_resolved.json', '{}')
  await put(application, 'debug/tasks/other.log', 'unregistered log')

  await expect(writeMasLogBundle({ application, runtime }, path)).resolves.toEqual({
    success: true,
    skippedPaths: [],
  })
  const archive = await inspect(path)
  expect(
    archive
      .getEntries()
      .map(entry => entry.entryName)
      .sort()
  ).toEqual([...admitted.map(([, name]) => name), 'frontend.log', 'rotated/' + appRotation].sort())
  for (const [, name, , redacted] of admitted) {
    const text = archive.readAsText(name)
    expect(text).toBe(redacted + '\n')
    expect(text).not.toContain('fixture')
  }
  expect(archive.readAsText('rotated/' + appRotation)).toBe('application rotation password="***"\n')
  expect(archive.readAsText('frontend.log')).toBe('<HOME>/fixture\n')
})

it('打包版共用根目录时不重复收录 Runtime 日志', async () => {
  const { application, path } = await fixture()
  const runtime = application
  await put(application, 'debug/app.log', 'token=fixture-app\n')
  await put(runtime, 'debug/runtime/backend-supervise.log', 'refresh token=fixture-runtime\n')
  await expect(writeMasLogBundle({ application, runtime }, path)).resolves.toMatchObject({
    success: true,
  })
  const archive = await inspect(path)
  expect(archive.getEntries().map(entry => entry.entryName)).toEqual([
    'app.log',
    'runtime/backend-supervise.log',
  ])
  expect(archive.readAsText('runtime/backend-supervise.log')).toBe('refresh token=***\n')
})

it('二进制、过大或坏的轮转日志不原样回退，记录遗漏原因', async () => {
  const { application, runtime, path } = await fixture()
  await put(application, 'debug/app.log', 'supported auth token=fixture-sanitized\n')
  await put(application, 'debug/frontend.log', Buffer.from([0x81, 0x00, 0xff]))
  const tooLarge = await put(application, 'debug/frontend.old.log', '')
  await truncate(tooLarge, 32 * 1024 * 1024 + 1)
  const misnamed = new AdmZip()
  misnamed.addFile('settings.json', Buffer.from('{"token":"fixture-never-copy"}'))
  const rotated = 'app.2026-12-16_10-20-30_000001.log.zip'
  await put(application, 'debug/' + rotated, misnamed.toBuffer())
  await put(application, 'debug/app.log.zip', 'corrupt archive token=fixture-never-copy')
  await put(application, 'debug/app.log.gz', 'unsupported compression')
  const result = await writeMasLogBundle({ application, runtime }, path)
  expect(result).toMatchObject({
    success: true,
    skippedPaths: [rotated, 'app.log.zip', 'frontend.log', 'frontend.old.log'],
  })
  const archive = await inspect(path)
  expect(archive.getEntries().map(entry => entry.entryName)).toEqual([
    'app.log',
    'log-export-omissions.json',
  ])
  expect(JSON.parse(archive.readAsText('log-export-omissions.json'))).toEqual([
    { path: rotated, reason: 'invalid-log' },
    { path: 'app.log.zip', reason: 'invalid-log' },
    { path: 'frontend.log', reason: 'invalid-log' },
    { path: 'frontend.old.log', reason: 'too-large' },
  ])
})

it('不跟随日志目录联接或已知文件名的硬链接', async () => {
  const { application, runtime, path } = await fixture()
  await put(application, 'debug/app.log', 'log kept\n')
  const unrelated = await put(runtime, 'other/host.log', 'outside fixture')
  await link(unrelated, join(application, 'debug', 'frontend.log'))
  await symlink(dirname(unrelated), join(application, 'debug', 'desktop-session'), 'junction')
  const result = await writeMasLogBundle({ application, runtime }, path)
  expect(result.success ? [...result.skippedPaths].sort() : result).toEqual([
    'desktop-session/',
    'frontend.log',
  ])
  expect((await inspect(path)).getEntries().map(entry => entry.entryName)).toEqual([
    'app.log',
    'log-export-omissions.json',
  ])
})

it('没有成功脱敏的日志时不替换已有 ZIP，也不留临时文件', async () => {
  const { application, runtime, path } = await fixture()
  await put(application, 'debug/app.log', Buffer.from([0x00, 0xfe]))
  const prior = new AdmZip()
  prior.addFile('earlier.log', Buffer.from('earlier archive'))
  await writeFile(path, prior.toBuffer())
  await expect(writeMasLogBundle({ application, runtime }, path)).resolves.toEqual({
    success: false,
    errorCode: 'no-files',
  })
  expect((await inspect(path)).readAsText('earlier.log')).toBe('earlier archive')
  expect((await readdir(dirname(path))).sort()).toEqual(['app', 'logs.zip'])
})

it('拒绝把源轮转文件当成输出 ZIP', async () => {
  const { application, runtime } = await fixture()
  const bytes = Buffer.from('existing rotation')
  const path = await put(application, 'debug/app.log.zip', bytes)
  await expect(writeMasLogBundle({ application, runtime }, path)).rejects.toThrow(
    'mas_log_export_destination_is_source'
  )
  expect(await readFile(path)).toEqual(bytes)
})

it('真实格式的大后端日志与其压缩轮转不按文件体积裁剪', async () => {
  const { application, runtime, path } = await fixture()
  const first =
    '2026-12-16 10:20:30.000 | INFO     | fixture | first pwd="sensitive first marker"\n'
  const repeated = '2026-12-16 10:20:31.000 | DEBUG    | fixture | ' + 'status '.repeat(1024) + '\n'
  const last =
    '2026-12-16 10:20:32.000 | INFO     | fixture | last token=\nfixture-cross-line-token\n'
  const body = first + repeated.repeat(5000) + last
  expect(Buffer.byteLength(body)).toBeGreaterThan(32 * 1024 * 1024)
  await put(application, 'debug/app.log', body)
  const logName = 'app.2026-12-16_10-20-30_000001.log'
  const rotated = new AdmZip()
  rotated.addFile(logName, Buffer.from(body))
  await put(application, 'debug/' + logName + '.zip', rotated.toBuffer())

  await expect(writeMasLogBundle({ application, runtime }, path)).resolves.toEqual({
    success: true,
    skippedPaths: [],
  })
  const archive = await inspect(path)
  const expected =
    first.replace('sensitive first marker', '***') +
    repeated.repeat(5000) +
    last.replace('fixture-cross-line-token', '***')
  expect(archive.readAsText('app.log')).toBe(expected)
  expect(archive.readAsText('rotated/' + logName)).toBe(expected)
}, 30_000)

it('Runtime 的实际带空格命令名及大卷按完整 NDJSON 脱敏', async () => {
  const { application, runtime, path } = await fixture()
  const row =
    JSON.stringify({
      timestamp: '2026-12-16T10:20:30.000Z',
      command: 'backend supervise',
      message: 'status '.repeat(8192),
      details: { pathSet: true, userIdentity: 'fixture-privacy' },
    }) + '\n'
  const body = row.repeat(600)
  expect(Buffer.byteLength(body)).toBeGreaterThan(32 * 1024 * 1024)
  await put(runtime, 'debug/runtime/backend supervise-20261216.001.log', body)
  await put(runtime, 'debug/runtime/workspace stage-20261216.log', 'token=fixture-rotate\n')
  await put(runtime, 'debug/runtime/other-app-20261216.log', 'not a Runtime command')
  await expect(writeMasLogBundle({ application, runtime }, path)).resolves.toEqual({
    success: true,
    skippedPaths: [],
  })
  const archive = await inspect(path)
  expect(archive.getEntries().map(entry => entry.entryName)).toEqual([
    'runtime/backend supervise-20261216.001.log',
    'runtime/workspace stage-20261216.log',
  ])
  const redacted = archive.readAsText('runtime/backend supervise-20261216.001.log')
  expect(redacted).toBe(row.replace('fixture-privacy', '***').repeat(600))
  expect(archive.readAsText('runtime/workspace stage-20261216.log')).toBe('token=***\n')
}, 25_000)

it('结构化日志保留布尔环境信号与有效 JSON，并遮蔽凭据和字符串路径', async () => {
  const { application, runtime, path } = await fixture()
  const timestamp = '2026-12-16 10:20:32,000 '
  const diagnostic = {
    event: 'runtime',
    pathSet: true,
    message: 'Cookie: a=fixture-json-a; b=fixture-json-b',
    details: { clientPath: 'C:\\other\\private folder', pwd: 'fixture password' },
    phone: 'fixture phone',
    cellphone: 'fixture cellphone',
    useridentity: 'fixture identity',
  }
  await put(
    application,
    'debug/desktop-session/executor-start.log.1',
    timestamp + JSON.stringify(diagnostic) + '\n'
  )
  await put(
    application,
    'debug/app.log',
    'Cookie: a=fixture-cookie-a; b=fixture-cookie-b\n' +
      'Authorization: Digest username="fixture-account", response="fixture-response"\n' +
      'request https://fixture-user:fixture-pass@example.invalid/?login_ticket=fixture-ticket&public=1\n'
  )
  await writeMasLogBundle({ application, runtime }, path)
  const archive = await inspect(path)
  const json = archive.readAsText('desktop-session/executor-start.log.1')
  expect(json.startsWith(timestamp)).toBe(true)
  expect(JSON.parse(json.slice(timestamp.length))).toEqual({
    event: 'runtime',
    pathSet: true,
    message: 'Cookie: ***',
    details: { clientPath: '***', pwd: '***' },
    phone: '***',
    cellphone: '***',
    useridentity: '***',
  })
  expect(archive.readAsText('app.log')).toBe(
    'Cookie: ***\nAuthorization: ***\nrequest https://***@example.invalid/?login_ticket=***&public=1\n'
  )
})
