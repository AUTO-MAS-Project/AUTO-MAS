import { access, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import {
  UpdateMaterial,
  isPreviousHandoffOwnerAlive,
  recoverUpdateMaterials,
} from './updateStaging'

const native = vi.hoisted(() => ({ processes: vi.fn(), warn: vi.fn() }))
vi.mock('./logger', () => ({ getLogger: () => ({ warn: native.warn }) }))
vi.mock('node:child_process', () => ({
  execFile: (
    _file: string,
    _args: string[],
    _options: unknown,
    callback: (error: Error | null, output?: string) => void
  ) => {
    // 仅控制系统进程清单，记录读写与目录回收均执行生产实现。
    try {
      callback(null, JSON.stringify(native.processes()))
    } catch (error) {
      callback(error as Error)
    }
  },
}))

const frontend = {
  pid: process.pid,
  name: 'frontend.exe',
  started: 'front-start',
  executable: process.execPath,
  command: 'frontend',
}
const roots: string[] = []
it('已退出的持有者无需启动 PowerShell', async () => {
  vi.spyOn(process, 'kill').mockImplementation(() => {
    throw Object.assign(new Error('gone'), { code: 'ESRCH' })
  })
  await expect(
    isPreviousHandoffOwnerAlive(process.pid + 1, new Date().toISOString())
  ).resolves.toBe(false)
  expect(native.processes).not.toHaveBeenCalled()
})
it('用进程启动时间区分旧 Electron 和复用的 PID', async () => {
  vi.spyOn(process, 'kill').mockReturnValue(true)
  const pid = process.pid + 1
  const started = '2026-12-12T10:00:00.000Z'
  native.processes.mockReturnValue([
    { ...frontend, pid, started: '2026-12-12T10:00:00.0000123+00:00' },
  ])
  await expect(isPreviousHandoffOwnerAlive(pid, started)).resolves.toBe(true)
  native.processes.mockReturnValue([{ ...frontend, pid, started: '2026-12-12T10:00:00.500Z' }])
  await expect(isPreviousHandoffOwnerAlive(pid, started)).resolves.toBe(true)
  native.processes.mockReturnValue([{ ...frontend, pid, started: '2026-12-12T10:00:02.000Z' }])
  await expect(isPreviousHandoffOwnerAlive(pid, started)).resolves.toBe(false)
  native.processes.mockReturnValue([{ ...frontend, pid, started: '2026-12-12T09:59:59.999Z' }])
  await expect(isPreviousHandoffOwnerAlive(pid, started)).resolves.toBe(true)
  native.processes.mockReturnValue([{ ...frontend, pid, started: '2026-12-12T09:59:57.999Z' }])
  await expect(isPreviousHandoffOwnerAlive(pid, started)).resolves.toBe(false)
  await expect(isPreviousHandoffOwnerAlive(pid, started, process.execPath)).resolves.toBe(false)
  await expect(
    isPreviousHandoffOwnerAlive(pid, started, process.execPath + '.other')
  ).resolves.toBe(false)
  native.processes.mockReturnValue([{ ...frontend, pid, started: null }])
  await expect(isPreviousHandoffOwnerAlive(pid, started)).resolves.toBe(true)
  native.processes.mockReturnValue([])
  await expect(isPreviousHandoffOwnerAlive(pid, started)).resolves.toBe(false)
})
afterEach(async () => {
  // 删除本用例的隔离根，不接触用户暂存目录。
  await Promise.all(roots.splice(0).map(root => rm(root, { recursive: true, force: true })))
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

async function expectReleased(directory: string, cleanup: () => Promise<void>): Promise<void> {
  const outcome = async () => {
    try {
      await access(directory)
      return 'present'
    } catch (error) {
      return (error as NodeJS.ErrnoException).code
    }
  }
  await cleanup()
  if ((await outcome()) === 'ENOENT') return

  // Windows can briefly hold a newly written file open. Only retry an observed filesystem error.
  const [, warnedPath, failure] = native.warn.mock.lastCall ?? []
  expect(warnedPath).toBe(directory)
  expect(['EBUSY', 'EPERM', 'EACCES', 'ENOTEMPTY']).toContain(failure?.code)
  await expect
    .poll(async () => {
      await cleanup()
      return outcome()
    })
    .toBe('ENOENT')
}

it('可用材料在原前端存活时保留，进程退出或 PID 被复用后回收', async () => {
  const root = await mkdtemp(join(tmpdir(), 'mas-stage-'))
  roots.push(root)
  native.processes.mockReturnValue([frontend])
  const material = await UpdateMaterial.create(root, 'runtime', 'v1.0.0')
  const file = join(material.directory, 'runtime.exe')
  await writeFile(file, 'runtime')
  await material.setPhase('ready')
  await recoverUpdateMaterials(root)
  expect(await readFile(file, 'utf8')).toBe('runtime')
  native.processes.mockReturnValue([{ ...frontend, started: 'reused-pid' }])
  await expectReleased(material.directory, () => recoverUpdateMaterials(root))
})

it.each([true, false])('安装交接在 PID 记录%s时保留真实安装进程，结束后才删除', async recorded => {
  const root = await mkdtemp(join(tmpdir(), 'mas-handoff-'))
  roots.push(root)
  native.processes.mockReturnValue([frontend])
  const material = await UpdateMaterial.create(root, 'package', 'v5.9.0')
  await material.setPhase('ready')
  await material.setPhase('handoff')
  const loader = {
    pid: 8765,
    name: 'AUTO-MAS-Setup.exe',
    started: 'setup-start',
    executable: join(material.directory, 'AUTO-MAS-Setup.exe'),
    command: 'setup',
  }
  native.processes.mockReturnValue([frontend, loader])
  if (recorded) await material.recordInstaller(loader.pid)
  // 模拟旧前端退出，新前端在实际安装进程仍运行时启动；加载器即使异常退出也不能误删。
  const engine = {
    pid: 8766,
    name: 'setup.tmp',
    started: 'engine-start',
    executable: 'C:\\Temp\\setup.tmp',
    command: `/SL5="${loader.executable}"`,
  }
  native.processes.mockReturnValue([engine])
  await material.dispose()
  await material.installerExited()
  await recoverUpdateMaterials(root)
  await expect(access(material.directory)).resolves.toBeUndefined()
  native.processes.mockReturnValue([])
  await expectReleased(material.directory, () =>
    recorded ? material.installerExited() : recoverUpdateMaterials(root)
  )
})

it('进程查询失败或安装进程命令不可读时保留材料，后续可确认结束再回收', async () => {
  const root = await mkdtemp(join(tmpdir(), 'mas-unknown-'))
  roots.push(root)
  native.processes.mockReturnValue([frontend])
  const material = await UpdateMaterial.create(root, 'package', 'v5.9.0')
  await material.setPhase('handoff')
  native.processes.mockImplementation(() => {
    throw new Error('process query denied')
  })
  await recoverUpdateMaterials(root)
  await expect(access(material.directory)).resolves.toBeUndefined()
  native.processes.mockReturnValue([
    { pid: 11, name: 'setup.tmp', started: 'unknown', executable: null, command: null },
  ])
  await recoverUpdateMaterials(root)
  await expect(access(material.directory)).resolves.toBeUndefined()
  native.processes.mockReturnValue([])
  await expectReleased(material.directory, () => recoverUpdateMaterials(root))
})
