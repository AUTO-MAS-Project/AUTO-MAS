import { readSolverInputPreview, solvePluginPreview } from './solverInputPreview'
import { spawn } from 'child_process'
import { EventEmitter, once } from 'node:events'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import { RuntimeClient } from './client'
import { RuntimeClientError } from './protocol'

vi.mock('child_process', () => ({ spawn: vi.fn() }))
vi.mock('node:fs/promises', async importOriginal => {
  const fs = await importOriginal<typeof import('node:fs/promises')>()
  return { ...fs, rm: vi.fn(fs.rm) }
})
// logger 会拉起 electron-log，与本模块逻辑无关，直接替换掉；共用一个实例以便断言日志调用。
const loggerMock = vi.hoisted(() => ({
  error: vi.fn(),
  warn: vi.fn(),
  info: vi.fn(),
  debug: vi.fn(),
}))
vi.mock('../logger', () => ({
  getLogger: () => loggerMock,
}))

const fixturesDir = join(dirname(fileURLToPath(import.meta.url)), '__fixtures__')

/** 夹具由本机构建的 auto-mas-runtime.exe 真实跑出来，不是手写的。 */
function fixture(name: string): string {
  return readFileSync(join(fixturesDir, name), 'utf8')
}

// ==================== 假子进程 ====================

/** 同步投递数据的假可读流，避免测试里跟 PassThrough 的异步节奏纠缠。 */
class FakeReadable extends EventEmitter {
  setEncoding(): this {
    return this
  }

  feed(text: string): void {
    this.emit('data', text)
  }
}

class FakeWritable extends EventEmitter {
  destroyed = false
  writableEnded = false

  write(): boolean {
    return true
  }
}

class FakeChild extends EventEmitter {
  readonly stdout = new FakeReadable()
  readonly stderr = new FakeReadable()
  readonly stdin = new FakeWritable()
  readonly pid = 4242
  exitCode: number | null = null
  signalCode: NodeJS.Signals | null = null
  killed = false

  kill(signal?: NodeJS.Signals): boolean {
    if (this.killed || this.exitCode !== null) return true
    this.killed = true
    this.close(null, signal ?? 'SIGTERM')
    return true
  }

  close(code: number | null, signal: NodeJS.Signals | null = null): void {
    this.exitCode = code
    this.signalCode = signal
    this.emit('close', code, signal)
  }
}

const spawnMock = vi.mocked(spawn)

function mockSpawn(): FakeChild {
  const child = new FakeChild()
  spawnMock.mockReturnValue(child as never)
  return child
}

// Runtime 可执行文件的存在性用 fs.existsSync 判断，这里借用一定存在的 node 自身路径。
const RUNTIME_PATH = process.execPath
const APP_ROOT = 'D:\\AUTO-MAS'

function createClient(overrides: Record<string, unknown> = {}) {
  return new RuntimeClient({ runtimePath: RUNTIME_PATH, appRoot: APP_ROOT, ...overrides })
}

function line(event: Record<string, unknown>): string {
  return `${JSON.stringify(event)}\n`
}

beforeEach(() => {
  spawnMock.mockReset()
  for (const fn of Object.values(loggerMock)) fn.mockClear()
})

afterEach(() => {
  vi.useRealTimers()
})

it('passes operation identity and independent data root to Runtime without changing v1 framing', async () => {
  const child = mockSpawn()
  const id = '01K9T1B000A1B2C3D4E5F6G7H8'
  const dataRoot = join(tmpdir(), 'separate data')
  const pending = createClient().operation('verify-takeover', id, dataRoot)
  const [hello, , result] = fixture('version.ndjson')
    .trim()
    .split('\n')
    .map(row => JSON.parse(row))
  child.stdout.feed(
    line({
      ...hello,
      operationId: id,
      command: 'operation verify-takeover',
      capabilities: ['operation.handoff.v1'],
    }) + line({ ...result, operationId: id, details: { oldBackendExited: true } })
  )
  child.close(0)
  const run = await pending
  expect(run.argv).toEqual([
    '--app-root',
    APP_ROOT,
    '--output',
    'ndjson',
    '--protocol',
    '1',
    'operation',
    'verify-takeover',
    '--operation-id',
    id,
    '--data-root',
    dataRoot,
  ])
  expect(run.hello.capabilities).toContain('operation.handoff.v1')
  expect(run.result.details.oldBackendExited).toBe(true)
})

describe('一次性命令退出', () => {
  it('无法确认退出时有界失败，迟到 hello 不交出控制权并保留进程供再次清理', async () => {
    vi.useFakeTimers()
    const versionLines = fixture('version.ndjson').trim().split('\n')
    const hello = JSON.parse(versionLines[0])
    for (const kind of ['run', 'supervise'] as const) {
      const command = kind === 'run' ? 'workspace check' : 'backend supervise'
      const lateOutput =
        line({ ...hello, command, capabilities: ['stdin.cancel', 'stdin.shutdown'] }) +
        line({
          protocol: 1,
          type: 'state',
          operationId: hello.operationId,
          sequence: 2,
          timestamp: hello.timestamp,
          stage: 'backend.run',
          status: 'running',
          message: 'ready',
          details: { baseUrl: 'http://127.0.0.1:37491' },
        }) +
        `${versionLines[2]}\n`

      // close 到达前都归客户端持有；有界失败也不能把未退出进程当成可重启。
      for (const confirmsClose of [true, false]) {
        const client = createClient()
        const child = mockSpawn()
        const terminate = vi.spyOn(child, 'kill').mockImplementation(() => {
          child.killed = true
          return true
        })
        const spawnsBefore = spawnMock.mock.calls.length
        const onStarted = vi.fn()
        const onEvent = vi.fn()
        const onState = vi.fn()
        const options = { handshakeTimeoutMs: 20, onStarted, onEvent, onState }
        let finished = false
        const pending = (
          kind === 'run'
            ? client.run(['workspace', 'check'], options)
            : client.supervise({ mode: 'managed', ...options })
        )
          .catch(error => error)
          .finally(() => {
            finished = true
          })
        expect(client.hasActiveSessions).toBe(true)
        await vi.advanceTimersByTimeAsync(20)
        expect(terminate).toHaveBeenCalledTimes(1)
        expect(finished).toBe(false)
        child.stdout.feed(lateOutput)
        await Promise.resolve()
        expect(onStarted).not.toHaveBeenCalled()
        expect(onEvent).not.toHaveBeenCalled()
        expect(onState).not.toHaveBeenCalled()
        expect(client.hasActiveSessions).toBe(true)

        if (confirmsClose) {
          child.close(7)
          expect(await pending).toMatchObject({
            code: 'RUNTIME_HANDSHAKE_TIMEOUT',
            details: { command, processExited: true, exitCode: 7 },
          })
        } else {
          await vi.advanceTimersByTimeAsync(2000)
          expect(await pending).toMatchObject({
            code: 'RUNTIME_HANDSHAKE_TIMEOUT',
            details: { command, processExited: false, exitCode: null },
          })
          child.stdout.feed(lateOutput)
          expect(onStarted).not.toHaveBeenCalled()
          expect(onEvent).not.toHaveBeenCalled()
          expect(onState).not.toHaveBeenCalled()
          expect(client.hasActiveSessions).toBe(true)
          const firstStop = client.stop(0).catch(error => error)
          await vi.advanceTimersByTimeAsync(2000)
          expect(await firstStop).toMatchObject({ code: 'RUNTIME_EXITED_UNEXPECTEDLY' })
          expect(client.hasActiveSessions).toBe(true)
          await expect(client.run(['doctor'])).rejects.toBeInstanceOf(Error)
          await expect(client.supervise({ mode: 'managed' })).rejects.toBeInstanceOf(Error)
          expect(spawnMock).toHaveBeenCalledTimes(spawnsBefore + 1)

          let stopped = false
          const secondStop = client.stop(0).then(() => {
            stopped = true
          })
          await vi.advanceTimersByTimeAsync(0)
          expect(terminate).toHaveBeenCalledTimes(3)
          expect(stopped).toBe(false)
          child.close(0)
          await secondStop
          await client.stop(0)
          expect(terminate).toHaveBeenCalledTimes(3)
        }
        expect(client.hasActiveSessions).toBe(false)
        expect(spawnMock).toHaveBeenCalledTimes(spawnsBefore + 1)
      }

      const client = createClient()
      const child = mockSpawn()
      const spawnsBefore = spawnMock.mock.calls.length
      const pending = (
        kind === 'run' ? client.run(['bootstrap']) : client.supervise({ mode: 'managed' })
      ).catch(error => error)
      expect(client.hasActiveSessions).toBe(true)
      const stopping = client.stop(20)
      await vi.advanceTimersByTimeAsync(20)
      await stopping
      expect(await pending).toMatchObject({
        code: 'RUNTIME_EXITED_UNEXPECTEDLY',
        details: { command: kind === 'run' ? 'bootstrap' : command, processExited: true },
      })
      expect(child.killed).toBe(true)
      expect(client.hasActiveSessions).toBe(false)
      await expect(client.run(['doctor'])).rejects.toBeInstanceOf(Error)
      await expect(client.supervise({ mode: 'managed' })).rejects.toBeInstanceOf(Error)
      expect(spawnMock).toHaveBeenCalledTimes(spawnsBefore + 1)
    }

    const deniedClient = createClient()
    const deniedChild = mockSpawn()
    deniedChild.kill = () => true
    let deniedFinished = false
    const denied = deniedClient
      .run(['workspace', 'check'])
      .catch(error => error)
      .finally(() => {
        deniedFinished = true
      })
    deniedChild.emit('error', Object.assign(new Error('access denied'), { code: 'EACCES' }))
    await vi.advanceTimersByTimeAsync(0)
    expect(deniedFinished).toBe(false)
    expect(deniedClient.hasActiveSessions).toBe(true)
    deniedChild.close(-13)
    expect(await denied).toMatchObject({
      code: 'RUNTIME_SPAWN_FAILED',
      cause: { code: 'EACCES' },
      details: { processExited: true, exitCode: -13 },
    })
    expect(deniedClient.hasActiveSessions).toBe(false)

    const exitedClient = createClient()
    const exitedChild = mockSpawn()
    const exited = exitedClient.run(['doctor'])
    exitedChild.stdout.feed(line({ ...hello, command: 'doctor' }))
    exitedChild.stderr.feed('panic: 崩了\n')
    exitedChild.close(50)
    await expect(exited).rejects.toMatchObject({
      code: 'RUNTIME_EXITED_UNEXPECTEDLY',
      details: { processExited: true, exitCode: 50 },
    })
    expect(exitedClient.hasActiveSessions).toBe(false)

    const { spawn: nativeSpawn } =
      await vi.importActual<typeof import('child_process')>('child_process')
    let nativeChild: ReturnType<typeof nativeSpawn> | undefined
    spawnMock.mockImplementation((_command, _args, options) => {
      nativeChild = nativeSpawn(
        process.execPath,
        ['-e', "process.stderr.write('private diagnostic'); setInterval(() => {}, 1000);"],
        options
      )
      return nativeChild as never
    })
    try {
      const client = createClient()
      const pending = client
        .supervise({ mode: 'managed', handshakeTimeoutMs: 20 })
        .catch(error => error)
      const closed = once(nativeChild!, 'close')
      await once(nativeChild!.stderr!, 'data')
      await vi.advanceTimersByTimeAsync(20)
      expect(await pending).toMatchObject({
        code: 'RUNTIME_HANDSHAKE_TIMEOUT',
        details: { processExited: true },
      })
      await closed
      expect(client.hasActiveSessions).toBe(false)
    } finally {
      if (nativeChild && nativeChild.exitCode === null && nativeChild.signalCode === null) {
        const closed = once(nativeChild, 'close')
        nativeChild.kill('SIGKILL')
        await closed
      }
    }

    const privateClient = createClient()
    const privateChild = mockSpawn()
    const privateRun = privateClient.run(['version', '--private', 'private-argument'])
    privateChild.stderr.feed('private-stderr')
    privateChild.stdout.feed(
      fixture('version.ndjson')
        .trim()
        .split('\n')
        .map(raw => {
          const event = JSON.parse(raw)
          return line(event.type === 'progress' ? { ...event, message: 'private-stdout' } : event)
        })
        .join('')
    )
    privateChild.close(0)
    expect(await privateRun).toMatchObject({ success: true })
    const diagnostics = loggerMock.info.mock.calls
      .map(([message]) => String(message))
      .filter(message => message.startsWith('[Runtime进程] '))
      .join('\n')
    expect(diagnostics).not.toBe('')
    for (const secret of [
      'private diagnostic',
      'private-argument',
      'private-stderr',
      'private-stdout',
      APP_ROOT,
      RUNTIME_PATH,
    ]) {
      expect(diagnostics).not.toContain(JSON.stringify(secret).slice(1, -1))
    }
  })

  it.each(['ignore-cancel', 'finish-commit'])(
    '原生子进程 %s 时确认真实退出并保留终态',
    async behavior => {
      const { spawn: nativeSpawn } =
        await vi.importActual<typeof import('child_process')>('child_process')
      const root = mkdtempSync(join(tmpdir(), 'mas-runtime-stop-'))
      const script = join(root, 'runtime.cjs')
      const lines = fixture('bootstrap-success.ndjson').trim().split('\n')
      writeFileSync(
        script,
        `
      process.stdout.write(${JSON.stringify(lines[0] + '\n')});
      let finishing = false;
      process.stdin.on('data', () => {
        if (${JSON.stringify(behavior === 'finish-commit')} && !finishing) {
          finishing = true;
          process.stdout.write(${JSON.stringify(lines.slice(1).join('\n') + '\n')}, () => process.exit(0));
        }
      });
      setInterval(() => {}, 1000);
    `
      )
      let child: ReturnType<typeof nativeSpawn> | undefined
      spawnMock.mockImplementation((_command, _args, options) => {
        child = nativeSpawn(process.execPath, [script], options)
        return child as never
      })
      const client = createClient()
      let started!: () => void
      const ready = new Promise<void>(resolve => {
        started = resolve
      })
      const work = client.run(['bootstrap'], { onStarted: () => started() }).catch(error => error)
      const closed = once(child!, 'close')
      try {
        await ready
        await client.stop(200)
        await closed
        const outcome = await work
        expect(client.hasActiveSessions).toBe(false)
        expect(child!.exitCode !== null || child!.signalCode !== null).toBe(true)
        if (behavior === 'finish-commit') {
          expect(outcome).toMatchObject({
            success: true,
            code: 'OK',
            exitCode: 0,
            result: { stage: 'bootstrap', status: 'ready_to_start' },
          })
          expect(child!.killed).toBe(false)
        } else {
          expect(outcome).toMatchObject({
            code: 'RUNTIME_EXITED_UNEXPECTEDLY',
            details: { command: 'bootstrap', processExited: true },
          })
          expect(child!.killed).toBe(true)
        }
      } finally {
        if (child && child.exitCode === null && child.signalCode === null) {
          const exited = once(child, 'close')
          child.kill('SIGKILL')
          await exited
        }
        rmSync(root, { recursive: true, force: true })
      }
    }
  )
})

// ==================== run ====================

describe('RuntimeClient.run', () => {
  it('握手后的坏行只记录并回调，不 kill 在途命令', async () => {
    const [helloLine, progressLine, resultLine] = fixture('version.ndjson').trim().split('\n')
    for (const invalidLine of [
      '{"protocol":1,\n',
      line({ ...JSON.parse(helloLine), protocol: 2 }),
    ]) {
      const client = createClient()
      const child = mockSpawn()
      const onStarted = vi.fn()
      const onProtocolError = vi.fn()
      const pending = client.run(['version'], { onStarted, onProtocolError })
      child.stdout.feed(invalidLine)
      const malformed = invalidLine.startsWith('{"protocol":1,')
      await expect(pending).rejects.toMatchObject({
        code: malformed ? 'RUNTIME_PROTOCOL_ERROR' : 'RUNTIME_PROTOCOL_MISMATCH',
        retryable: false,
        details: malformed
          ? { line: '{"protocol":1,', processExited: true }
          : { actualProtocol: 2, expectedProtocol: 1, processExited: true },
      })
      expect(onStarted).not.toHaveBeenCalled()
      expect(onProtocolError).toHaveBeenCalledTimes(malformed ? 1 : 0)
      expect(child.killed).toBe(true)
      expect(client.hasActiveSessions).toBe(false)
    }

    const client = createClient()
    const child = mockSpawn()
    const protocolErrors: RuntimeClientError[] = []
    const onStarted = vi.fn()

    const pending = client.run(['version'], {
      onStarted,
      onProtocolError: error => protocolErrors.push(error),
    })
    child.stdout.feed(`${helloLine}\n{"protocol":1,\n${progressLine}\n`)
    await Promise.resolve()

    expect(protocolErrors).toHaveLength(1)
    expect(protocolErrors[0]).toMatchObject({
      code: 'RUNTIME_PROTOCOL_ERROR',
      details: { line: '{"protocol":1,' },
    })
    expect(onStarted).toHaveBeenCalledTimes(1)
    expect(child.killed).toBe(false)

    child.stdout.feed(`${resultLine}\n`)
    child.close(0)
    const outcome = await pending

    expect(outcome.success).toBe(true)
    expect(outcome.protocolErrors).toHaveLength(1)
    expect(outcome.events.map(event => event.type)).toEqual(['hello', 'progress', 'result'])
    expect(child.killed).toBe(false)
    expect(client.hasActiveSessions).toBe(false)
  })
})

describe('RuntimeClient candidate 命令（T07）', () => {
  it('在线输入构造使用当前操作编号，并保留 HTTP 422 的查询未完成原因', async () => {
    const operationId = '01K9T7E000A1B2C3D4E5F6G7H8'
    const fetchPreview = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      Response.json(
        {
          detail: {
            code: 'TARGET_HOST_METADATA_MISSING',
            message: '目标依赖元数据缺失',
            queryIncomplete: true,
            retryable: true,
          },
        },
        { status: 422 }
      )
    )
    try {
      await expect(
        readSolverInputPreview(
          { kind: 'online', baseUrl: 'http://127.0.0.1:1' },
          { confirmedUninstalls: ['adapter_a'], operationId }
        )
      ).resolves.toMatchObject({
        status: 'error',
        code: 'TARGET_HOST_METADATA_MISSING',
        queryIncomplete: true,
        retryable: true,
      })
      expect(fetchPreview).toHaveBeenCalledWith(
        new URL('http://127.0.0.1:1/api/plugin/solver-input'),
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ confirmedUninstalls: ['adapter_a'], operationId }),
        })
      )
      expect(spawnMock).not.toHaveBeenCalled()
    } finally {
      fetchPreview.mockRestore()
    }
  })

  it.each(['removed', 'locked', 'running'])('preview cleanup: %s', async cleanup => {
    const appRoot = mkdtempSync(join(tmpdir(), 'mas-preview-cleanup-'))
    try {
      const attemptId = '01K9T7E000A1B2C3D4E5F6G7H8'
      const operationId = '01K9T1S000B2C3D4E5F6G7H8J9'
      const operations = join(appRoot, 'runtime-state', 'operations')
      const active = join(operations, operationId)
      mkdirSync(active, { recursive: true })
      const client = createClient({ appRoot })
      const child = mockSpawn()
      const baseline = { appVersion: 'v5.10.0-beta.1', sdkVersion: '5.10.0b1' }
      const pending = solvePluginPreview(
        client,
        {
          status: 'ok',
          readyToSolve: true,
          solverInput: {
            schemaVersion: 1,
            operationId: attemptId,
            target: { ...baseline, pythonVersion: '3.12.13', platform: 'win32-x64' },
            hostDependencies: [],
            requirements: [],
          },
          plugins: [],
          uninstallConflicts: [],
        },
        {
          operationId,
          attemptId,
          baseline,
          uninstalls: ['old-adapter'],
          targetPackage: 'new-adapter',
          signal: new AbortController().signal,
        }
      )
      await vi.waitFor(() => expect(spawnMock).toHaveBeenCalledOnce())
      expect(existsSync(join(operations, attemptId, 'solver-input.json'))).toBe(true)
      child.stdout.feed(
        line({
          protocol: 1,
          type: 'hello',
          operationId: attemptId,
          sequence: 1,
          timestamp: '2026-12-08T02:00:00Z',
          runtimeVersion: 'dev',
          command: 'candidate solve',
          capabilities: ['stdin.cancel', 'candidate.solve.v1'],
        }) +
          line({
            protocol: 1,
            type: 'result',
            operationId: attemptId,
            sequence: 2,
            timestamp: '2026-12-08T02:00:01Z',
            success: true,
            code: 'OK',
            stage: 'candidate.solve',
            status: 'succeeded',
            message: '联合求解完成',
            retryable: false,
            remediation: [],
            details: {
              operationId: attemptId,
              wheels: [{ package: 'New_Adapter', version: '2.0' }],
            },
          })
      )
      if (cleanup === 'locked')
        vi.mocked(rm).mockRejectedValueOnce(
          Object.assign(new Error('Windows locked'), { code: 'EBUSY' })
        )
      if (cleanup === 'running') {
        vi.spyOn(client, 'hasActiveSessions', 'get').mockReturnValue(true)
        vi.spyOn(client, 'stop').mockRejectedValue(new Error('Runtime exit unconfirmed'))
      }
      child.close(0)
      await expect(pending).resolves.toEqual({
        operationId,
        changes: {
          uninstalls: ['old-adapter'],
          resolved: [{ packageName: 'new-adapter', version: '2.0' }],
        },
      })
      expect(existsSync(join(operations, attemptId))).toBe(cleanup !== 'removed')
      expect(existsSync(active)).toBe(true)
      if (cleanup !== 'removed')
        expect(loggerMock.warn).toHaveBeenCalledWith(
          expect.stringContaining('预检暂存目录清理未完成')
        )
    } finally {
      rmSync(appRoot, { recursive: true, force: true })
    }
  })

  it('从本轮求解的本地证据生成报告，调用过程无需业务后端', async () => {
    const appRoot = mkdtempSync(join(tmpdir(), 'mas-candidate-conflict-'))
    try {
      const operationId = '01K9T7E000A1B2C3D4E5F6G7H8'
      const operationDir = join(appRoot, 'runtime-state', 'operations', operationId)
      mkdirSync(operationDir, { recursive: true })
      writeFileSync(
        join(operationDir, 'evidence.json'),
        JSON.stringify({
          schemaVersion: 1,
          operationId,
          outcome: 'unsolvable',
          sourceAttempts: [
            {
              tool: 'uv',
              status: 'unsolvable',
              queryIncomplete: false,
              stderr: 'Because auto-mas-adapter-test was not found in the package registry.',
            },
          ],
        })
      )
      const child = mockSpawn()
      const pending = createClient({ appRoot }).solveCandidate({
        operationId,
        plugins: [
          {
            pluginName: 'adapter_test',
            packageName: 'auto-mas-adapter-test',
            displayName: '测试插件',
            installedVersion: '1.0',
            effectiveSpecifier: 'auto-mas-adapter-test>=1.0',
            requiresDist: [],
            dependents: [],
            affectedData: { scripts: 2, plans: 0, games: 0 },
          },
        ],
      })
      child.stdout.feed(
        line({
          protocol: 1,
          type: 'hello',
          operationId,
          sequence: 1,
          timestamp: '2026-12-08T02:00:00Z',
          runtimeVersion: 'dev',
          command: 'candidate solve',
          capabilities: ['candidate.solve.v1'],
        }) +
          line({
            protocol: 1,
            type: 'result',
            operationId,
            sequence: 2,
            timestamp: '2026-12-08T02:00:01Z',
            success: false,
            code: 'DEPENDENCY_UNSOLVABLE',
            stage: 'candidate.solve',
            status: 'failed',
            message: '当前依赖组合无可行解',
            retryable: false,
            remediation: [],
            details: { operationId, outcome: 'unsolvable' },
          })
      )
      child.close(1)
      const run = await pending
      expect(run.conflictReport).toMatchObject({
        operationId,
        outcome: 'unsolvable',
        conflicts: [{ displayName: '测试插件', reason: 'missing_version' }],
      })
      expect(JSON.stringify(run.conflictReport)).not.toContain('package registry')
    } finally {
      rmSync(appRoot, { recursive: true, force: true })
    }
  })

  it('solveCandidate 落盘 solver-input.json 并以准确参数调用 candidate solve/prepare/verify', async () => {
    const appRoot = mkdtempSync(join(tmpdir(), 'auto-mas-t07-client-'))
    try {
      const opId = '01K9T7E000A1B2C3D4E5F6G7H8'
      const lockSha = '5dfc77aab142f01baf757cd4e62e66f8262a68022d9c69d2e6c534fe8e2b70ec'
      const client = createClient({ appRoot })

      // 1. 拒绝有依赖冲突的卸载预检，改选并重建输入后才落盘和求解。
      const baseline = {
        appVersion: 'v5.10.0-beta.1',
        sdkVersion: '5.10.0b1',
      }
      const solverInput = {
        schemaVersion: 1,
        operationId: opId,
        target: { ...baseline, pythonVersion: '3.12.13', platform: 'win32-x64' },
        hostDependencies: ['pydantic>=2.0'],
        requirements: ['auto-mas-maa-adapter==0.1.4'],
        sdkPinnedPackages: ['auto-mas-maa-adapter'],
      } as const
      const preview = {
        status: 'ok',
        solverInput: {
          ...solverInput,
          hostDependencies: [...solverInput.hostDependencies],
          requirements: [...solverInput.requirements],
          sdkPinnedPackages: [...solverInput.sdkPinnedPackages],
        },
        plugins: [
          {
            pluginName: 'adapter_core',
            packageName: 'auto-mas-adapter-core',
            displayName: '配套插件',
            installedVersion: '1.0',
            effectiveSpecifier: 'auto-mas-adapter-core>=1.0',
            requiresDist: [],
            dependents: ['adapter_a'],
            affectedData: { scripts: 2, plans: 1, games: 0 },
          },
        ],
      } as const
      await expect(
        solvePluginPreview(
          client,
          {
            ...preview,
            solverInput: {
              ...preview.solverInput,
              requirements: [...preview.solverInput.requirements, 'auto-mas-adapter-core>=1.0'],
            },
            readyToSolve: false,
            uninstallConflicts: [
              {
                pluginName: 'adapter_core',
                packageName: 'auto-mas-adapter-core',
                dependents: [
                  {
                    pluginName: 'adapter_a',
                    requirement: 'auto-mas-adapter-core>=1.0',
                    path: ['adapter_a', 'adapter_bridge', 'adapter_core'],
                  },
                ],
              },
            ],
          },
          {
            operationId: opId,
            attemptId: opId,
            baseline,
            uninstalls: ['adapter_core'],
            signal: new AbortController().signal,
          }
        )
      ).resolves.toMatchObject({
        report: {
          operationId: opId,
          outcome: 'uninstall_blocked',
          conflicts: [
            {
              displayName: '配套插件',
              dependents: ['adapter_a'],
              dependencyPaths: [['adapter_a', 'adapter_bridge', '配套插件']],
              requirements: ['auto-mas-adapter-core>=1.0'],
              affectedData: { scripts: 2, plans: 1, games: 0 },
            },
          ],
        },
      })
      const writtenPath = join(appRoot, 'runtime-state', 'operations', opId, 'solver-input.json')
      expect(spawnMock).not.toHaveBeenCalled()
      expect(existsSync(writtenPath)).toBe(false)

      const solveChild = mockSpawn()
      const solvePending = client.solveCandidate({
        operationId: opId,
        solverInput: { ...preview.solverInput, baseline },
        plugins: preview.plugins,
      })
      expect(JSON.parse(readFileSync(writtenPath, 'utf8'))).toMatchObject({
        schemaVersion: 1,
        operationId: opId,
        baseline,
        requirements: ['auto-mas-maa-adapter==0.1.4'],
      })
      expect(spawnMock).toHaveBeenLastCalledWith(
        RUNTIME_PATH,
        [
          '--app-root',
          appRoot,
          '--output',
          'ndjson',
          '--protocol',
          '1',
          'candidate',
          'solve',
          '--operation-id',
          opId,
        ],
        expect.anything()
      )
      solveChild.stdout.feed(
        line({
          protocol: 1,
          type: 'hello',
          operationId: opId,
          sequence: 1,
          timestamp: '2026-12-08T02:00:00Z',
          runtimeVersion: 'dev',
          command: 'candidate solve',
          capabilities: ['stdin.cancel', 'candidate.solve.v1'],
        }) +
          line({
            protocol: 1,
            type: 'result',
            operationId: opId,
            sequence: 2,
            timestamp: '2026-12-08T02:00:01Z',
            success: true,
            code: 'OK',
            stage: 'candidate.solve',
            status: 'succeeded',
            message: '联合求解完成',
            retryable: false,
            remediation: [],
            details: { operationId: opId, lockSha256: lockSha, selectedSource: 'pypi' },
          })
      )
      solveChild.close(0)
      const solveResult = await solvePending
      expect(solveResult.success).toBe(true)
      expect(solveResult.hello.capabilities).toContain('candidate.solve.v1')
      expect(solveResult.result.details.lockSha256).toBe(lockSha)

      // 2. prepareCandidate 与 verifyCandidate 透传锁哈希与源校验参数
      const prepareChild = mockSpawn()
      const preparePending = client.prepareCandidate({ operationId: opId })
      expect(spawnMock).toHaveBeenLastCalledWith(
        RUNTIME_PATH,
        expect.arrayContaining(['candidate', 'prepare', '--operation-id', opId]),
        expect.anything()
      )
      prepareChild.stdout.feed(
        line({
          protocol: 1,
          type: 'hello',
          operationId: opId,
          sequence: 1,
          timestamp: '2026-12-08T02:00:02Z',
          runtimeVersion: 'dev',
          command: 'candidate prepare',
          capabilities: ['stdin.cancel', 'candidate.solve.v1'],
        }) +
          line({
            protocol: 1,
            type: 'result',
            operationId: opId,
            sequence: 2,
            timestamp: '2026-12-08T02:00:03Z',
            success: true,
            code: 'OK',
            stage: 'candidate.prepare',
            status: 'succeeded',
            message: '独立候选环境准备完成',
            retryable: false,
            remediation: [],
            details: { operationId: opId, lockSha256: lockSha },
          })
      )
      prepareChild.close(0)
      expect((await preparePending).success).toBe(true)

      const expectedDigest = 'sha256:' + 'b'.repeat(64)
      const verifyChild = mockSpawn()
      const verifyPending = client.verifyCandidate({
        operationId: opId,
        expectedDigest,
      })
      expect(spawnMock).toHaveBeenLastCalledWith(
        RUNTIME_PATH,
        expect.arrayContaining([
          'candidate',
          'verify',
          '--operation-id',
          opId,
          '--expected-digest',
          expectedDigest,
        ]),
        expect.anything()
      )
      verifyChild.stdout.feed(
        line({
          protocol: 1,
          type: 'hello',
          operationId: opId,
          sequence: 1,
          timestamp: '2026-12-08T02:00:04Z',
          runtimeVersion: 'dev',
          command: 'candidate verify',
          capabilities: ['stdin.cancel', 'candidate.solve.v1'],
        }) +
          line({
            protocol: 1,
            type: 'result',
            operationId: opId,
            sequence: 2,
            timestamp: '2026-12-08T02:00:05Z',
            success: false,
            code: 'CANDIDATE_VERIFY_FAILED',
            stage: 'candidate.verify',
            status: 'failed',
            message: '候选环境核验未通过',
            retryable: true,
            remediation: ['retry-sync', 'open-log'],
            details: { mismatchReasons: ['changed baseline'] },
          })
      )
      verifyChild.close(50)
      const verifyResult = await verifyPending
      expect(verifyResult.success).toBe(false)
      expect(verifyResult.code).toBe('CANDIDATE_VERIFY_FAILED')

      // 3. operationId 不一致时提前拒绝，不拉起 Runtime
      const spawnsBeforeMismatch = spawnMock.mock.calls.length
      await expect(
        client.solveCandidate({
          operationId: opId,
          solverInput: {
            schemaVersion: 1,
            operationId: '01K9T7M000A1B2C3D4E5F6G7H8',
            target: {
              appVersion: 'v5.10.0-beta.1',
              sdkVersion: '5.10.0b1',
              pythonVersion: '3.12.13',
              platform: 'win32-x64',
            },
            baseline: { appVersion: 'v5.10.0-beta.1', sdkVersion: '5.10.0b1' },
            hostDependencies: [],
            requirements: [],
          },
        })
      ).rejects.toThrow('operationId 不一致')
      expect(spawnMock).toHaveBeenCalledTimes(spawnsBeforeMismatch)
    } finally {
      rmSync(appRoot, { recursive: true, force: true })
    }
  })
})

it.each(['solve', 'prepare'] as const)(
  'passes the preferred package index to candidate %s',
  async stage => {
    const opId = '01K9T7E000A1B2C3D4E5F6G7H8'
    const client = createClient({ mirrors: [{ kind: 'git', key: 'github' }] })
    const child = mockSpawn()
    const options = { operationId: opId, preferredPackageSource: 'aliyun' as const }
    const pending =
      stage === 'solve' ? client.solveCandidate(options) : client.prepareCandidate(options)
    expect(spawnMock).toHaveBeenCalledExactlyOnceWith(
      RUNTIME_PATH,
      [
        '--app-root',
        APP_ROOT,
        '--output',
        'ndjson',
        '--protocol',
        '1',
        '--mirror',
        'git=github',
        '--mirror',
        'package-index=aliyun',
        'candidate',
        stage,
        '--operation-id',
        opId,
      ],
      expect.anything()
    )
    child.stdout.feed(
      line({
        protocol: 1,
        type: 'hello',
        operationId: opId,
        sequence: 1,
        timestamp: '2026-12-08T02:00:00Z',
        runtimeVersion: 'dev',
        command: 'candidate ' + stage,
        capabilities: ['stdin.cancel', 'candidate.solve.v1'],
      }) +
        line({
          protocol: 1,
          type: 'result',
          operationId: opId,
          sequence: 2,
          timestamp: '2026-12-08T02:00:01Z',
          success: true,
          code: 'OK',
          stage: 'candidate.' + stage,
          status: 'succeeded',
          message: 'ok',
          retryable: false,
          remediation: [],
          details: { operationId: opId, selectedSource: 'pypi' },
        })
    )
    child.close(0)
    expect((await pending).result.details.selectedSource).toBe('pypi')
  }
)
