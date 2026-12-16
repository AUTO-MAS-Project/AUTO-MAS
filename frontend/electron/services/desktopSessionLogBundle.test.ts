import {
  access,
  link,
  mkdir,
  mkdtemp,
  readdir,
  readFile,
  realpath,
  rm,
  symlink,
  writeFile,
} from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import AdmZip = require('adm-zip')
import { writeDesktopSessionLogBundle } from './desktopSessionLogBundle'

const interrupted = vi.hoisted(() => ({ path: '' }))

vi.mock('node:fs/promises', async importOriginal => {
  const fs = await importOriginal<typeof import('node:fs/promises')>()
  return {
    ...fs,
    async open(...args: Parameters<typeof fs.open>) {
      const handle = await fs.open(...args)
      if (args[0] === interrupted.path) {
        const read = handle.createReadStream.bind(handle)
        // 模拟文件在通过初次校验后缩短；归档仍真实走写入、完成及替换入口。
        handle.createReadStream = options => read({ ...options, end: 1 })
      }
      return handle
    },
  }
})

let root: string
let application: string
let runtime: string
let destination: string

async function put(base: string, name: string, data: Buffer | string): Promise<void> {
  const file = join(base, name)
  await mkdir(dirname(file), { recursive: true })
  await writeFile(file, data)
}

beforeEach(async () => {
  root = await mkdtemp(join(tmpdir(), 'mas-desktop-logs-'))
  application = join(root, 'app')
  runtime = join(root, 'runtime-owner')
  destination = join(root, 'support.zip')
})

afterEach(async () => {
  interrupted.path = ''
  await rm(root, { recursive: true, force: true })
})

it('保留两处根目录中当前日志与轮转的原始字节，不添加配置、转储或其他文件', async () => {
  const compressed = new AdmZip()
  compressed.addFile('app.2026-12-16_10-20-30_000001.log', Buffer.from('older app log\n'))
  const raw = Buffer.from([0xff, 0x00, 0x0d, 0x0a, 0x81])
  const expected = new Map<string, Buffer>([
    ['application/app.log', raw],
    ['application/app.2026-12-16_10-20-30_000001.log.zip', compressed.toBuffer()],
    ['application/frontend.log', Buffer.from('Electron\r\n')],
    ['application/frontend.old.log', raw],
    ['application/frontend-lifecycle.log', raw],
    ['application/frontend-lifecycle.log.1', raw],
    ['application/startup-hardware.log.1', raw],
    ['desktop-session/host.log', raw],
    ['desktop-session/control.log.2', raw],
    ['desktop-session/lifecycle.log', raw],
    ['desktop-session/host-lifecycle.log.1', raw],
    ['desktop-session/executor-start.log.4', Buffer.concat([Buffer.alloc(600_000, 0x81), raw])],
    ['runtime/backend-supervise-20261216.log', raw],
    ['runtime/backend-supervise-20261216.003.log', raw],
    ['runtime/backend-supervise-attempt-20261216.001.log', raw],
    ['runtime/m5.log', Buffer.alloc(0)],
  ])
  for (const [entry, bytes] of expected) {
    const [section, name] = entry.split('/')
    const sourceRoot = section === 'runtime' ? runtime : application
    await put(sourceRoot, section === 'application' ? 'debug/' + name : 'debug/' + entry, bytes)
  }
  await put(application, 'config/Config.json', '{}')
  await put(application, 'debug/login.env', 'not a log')
  await put(application, 'debug/desktop-session/host.lock', 'not a log')
  await put(application, 'debug/desktop-session/pending_reboot_resolved.json', '{}')
  await put(application, 'debug/desktop-session/crash.dmp', raw)
  await put(runtime, 'debug/runtime/auth.json', '{}')
  await put(runtime, 'debug/runtime/other-app.log', 'not a Runtime log')
  await put(application, 'debug/task/app.log', 'not a direct source')
  await put(application, 'debug/runtime/backend-supervise-20261216.004.log', 'wrong Runtime root')

  await writeDesktopSessionLogBundle({ application, runtime }, destination)

  const entries = new AdmZip(await readFile(destination)).getEntries()
  expect(entries.map(entry => entry.entryName).sort()).toEqual([...expected.keys()].sort())
  for (const entry of entries) {
    expect(entry.getData().equals(expected.get(entry.entryName)!), entry.entryName).toBe(true)
  }
})

it('同一安装根的三个来源各收一次，并记录确实缺失的目录', async () => {
  runtime = application
  await put(application, 'debug/app.log', 'app')
  await put(application, 'debug/runtime/backend-supervise-20261216.log', 'runtime')
  await writeDesktopSessionLogBundle({ application, runtime }, destination)
  const zip = new AdmZip(await readFile(destination))
  expect(
    zip
      .getEntries()
      .map(entry => entry.entryName)
      .sort()
  ).toEqual([
    'application/app.log',
    'log-export-omissions.json',
    'runtime/backend-supervise-20261216.log',
  ])
  expect(JSON.parse(zip.readAsText('log-export-omissions.json'))).toEqual([
    { path: 'desktop-session/', reason: 'missing' },
  ])
})

it('不跟随跳出数据根的日志目录联接、符号链接或硬链接', async () => {
  await put(application, 'debug/app.log', 'allowed')
  await put(runtime, 'debug/runtime/m5.log', 'also allowed')
  const outside = join(root, 'unrelated')
  await put(outside, 'host.log', 'not allowed')
  await symlink(outside, join(application, 'debug', 'desktop-session'), 'junction')
  await link(join(outside, 'host.log'), join(application, 'debug', 'startup-hardware.log'))
  if (process.platform !== 'win32') {
    await symlink(join(outside, 'host.log'), join(application, 'debug', 'frontend.log'))
  }

  await writeDesktopSessionLogBundle({ application, runtime }, destination)

  const zip = new AdmZip(await readFile(destination))
  expect(zip.getEntry('desktop-session/host.log')).toBeNull()
  expect(zip.getEntry('application/frontend.log')).toBeNull()
  expect(zip.getEntry('application/startup-hardware.log')).toBeNull()
  expect(JSON.parse(zip.readAsText('log-export-omissions.json'))).toContainEqual({
    path: 'desktop-session/',
    reason: 'unsafe-path',
  })
})

it('没有日志时不产生空包；误把已有轮转选为输出位置不覆盖日志', async () => {
  await expect(writeDesktopSessionLogBundle({ application, runtime }, destination)).rejects.toThrow(
    'desktop_session_logs_unavailable'
  )
  await expect(access(destination)).rejects.toMatchObject({ code: 'ENOENT' })
  const archivedName = 'debug/app.2026-12-16_10-20-30_000001.log.zip'
  await put(application, archivedName, 'keep original')
  const archived = join(application, archivedName)
  await expect(writeDesktopSessionLogBundle({ application, runtime }, archived)).rejects.toThrow(
    'desktop_session_log_destination_is_source'
  )
  expect(await readFile(archived, 'utf8')).toBe('keep original')
})

it('读到半截日志失败时不替换已有的完整归档', async () => {
  const prior = new AdmZip()
  prior.addFile('previous.log', Buffer.from('完整的旧日志'))
  const bytes = prior.toBuffer()
  await put(root, 'support.zip', bytes)
  await put(application, 'debug/app.log', '新日志需要完整保存')
  interrupted.path = await realpath(join(application, 'debug', 'app.log'))

  await expect(
    writeDesktopSessionLogBundle({ application, runtime }, destination)
  ).rejects.toThrow()

  expect((await readFile(destination)).equals(bytes)).toBe(true)
  expect((await readdir(root)).filter(name => name.startsWith('.auto-mas-logs-'))).toEqual([])
})
