import { BrowserWindow } from 'electron'
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { patchConfigFile } from '../utils/configFile'
import { describeDesktopRuntime } from './desktopSessionService'
import type {
  LocalRdpAccountInput,
  LocalRdpChannel,
  LocalRdpMode,
  LocalRdpState,
} from './localRdpProtocol'

type Channel = Pick<LocalRdpChannel, 'id' | 'username' | 'sid'>
type Settings = { mode: LocalRdpMode; channels: Channel[] }
type Worker = ChildProcessWithoutNullStreams
type Lease = { child: Worker; closed: Promise<void>; holders: number }
type Connection = {
  child?: Worker
  done: Promise<void>
  finish: () => void
  window?: BrowserWindow
  release?: () => void
  phase: LocalRdpChannel['phase']
  detail?: string
  failed?: boolean
}

const unavailable = '当前系统不支持本地多用户 RDP'
const busy = '会话或系统操作进行中。请完成当前操作，再重试。'
const desktopMode = 'desktop-session'
const multiUserMode = 'local-rdp'
const supported = process.platform === 'win32' && process.arch === 'x64'

function isChannel(input: unknown): input is Channel {
  if (!input || typeof input !== 'object') return false
  const channel = input as Partial<Channel>
  return (
    typeof channel.id === 'string' &&
    typeof channel.username === 'string' &&
    typeof channel.sid === 'string' &&
    /^S-1-[\d-]+$/i.test(channel.sid)
  )
}

function send(child: Worker, request: object): void {
  child.stdin.write(JSON.stringify(request) + '\n')
}

function readReply<T>(child: Worker, timeout?: number): Promise<T> {
  return new Promise((resolve, reject) => {
    const reader = createInterface({ input: child.stdout })
    const onExit = () => finish(undefined, new Error('RDP 操作进程已退出'))
    const finish = (value?: T, error?: Error) => {
      clearTimeout(timer)
      reader.close()
      child.removeListener('close', onExit)
      if (error) reject(error)
      else resolve(value as T)
    }
    const timer =
      timeout === undefined
        ? undefined
        : setTimeout(() => {
            child.kill()
            finish(undefined, new Error('RDP 操作进程响应超时'))
          }, timeout)
    child.once('close', onExit)
    reader.once('line', line => {
      try {
        const reply: { ok: boolean; result: T; error?: string } = JSON.parse(line)
        if (reply.ok === true) finish(reply.result)
        else finish(undefined, new Error(reply.error || 'RDP 操作失败'))
      } catch {
        finish(undefined, new Error('无法读取 RDP 操作结果'))
      }
    })
  })
}

function watchProcess(child: Worker): Promise<void> {
  child.stdin.on('error', () => undefined)
  child.stderr.resume()
  // spawn 错误之后 Node 仍发送 close。所有调用共用这个清理边界。
  child.on('error', () => undefined)
  return new Promise(resolve => child.once('close', () => resolve()))
}

export class LocalRdpService {
  private root: string | undefined
  private connections = new Map<string, Connection>()
  private systemOperation = false
  private lease: Promise<Lease> | undefined

  constructor(
    private readonly defaultRoot: () => string,
    private readonly executable: () => string,
    private readonly desktopActive: () => boolean,
    private readonly changed: (state: LocalRdpState) => void
  ) {}

  private get configPath(): string {
    return join(this.root ?? this.defaultRoot(), 'config', 'local-rdp.json')
  }

  private settings(): Settings {
    let payload: unknown
    try {
      payload = JSON.parse(readFileSync(this.configPath, 'utf8'))
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
        return { mode: desktopMode, channels: [] }
      }
      throw new Error('无法读取本地多用户配置')
    }
    const data = payload as Partial<Settings> | null
    if (
      (data?.mode !== desktopMode && data?.mode !== multiUserMode) ||
      !Array.isArray(data.channels) ||
      !data.channels.every(isChannel) ||
      new Set(data.channels.map(channel => channel.id)).size !== data.channels.length ||
      new Set(data.channels.map(channel => channel.sid)).size !== data.channels.length
    ) {
      throw new Error('本地多用户配置无效')
    }
    return {
      mode: data.mode,
      channels: data.channels.map(({ id, username, sid }) => ({ id, username, sid })),
    }
  }

  get active(): boolean {
    return this.systemOperation || this.hasConnections()
  }

  private hasConnections(): boolean {
    return [...this.connections.values()].some(connection => connection.phase !== 'error')
  }

  desktopAllowed(): boolean {
    if (!supported) return true
    try {
      return this.settings().mode === desktopMode
    } catch {
      return false
    }
  }

  state(): LocalRdpState {
    const { mode, channels } = this.settings()
    return {
      supported,
      mode,
      busy: this.active || this.desktopActive(),
      channels: channels.map(channel => {
        const connection = this.connections.get(channel.id)
        return { ...channel, phase: connection?.phase ?? 'idle', detail: connection?.detail }
      }),
    }
  }

  async refreshState(): Promise<LocalRdpState> {
    if (supported && !this.root) {
      const runtime = await describeDesktopRuntime().catch(() => undefined)
      if (runtime) this.root = runtime.root
    }
    return this.state()
  }

  private publish(): void {
    try {
      this.changed(this.state())
    } catch {
      // 活动进程仍可清理，设置页主动读取时会显示配置错误。
    }
  }

  private async spawnOperations(): Promise<Worker> {
    if (!supported) throw new Error(unavailable)
    const runtime = await describeDesktopRuntime()
    this.root = runtime.root
    return spawn(runtime.python, ['-X', 'utf8', '-m', 'app.utils.windows.local_rdp'], {
      cwd: runtime.source,
      stdio: 'pipe',
      windowsHide: true,
    })
  }

  private async acquireLease(): Promise<() => void> {
    const pending = (this.lease ??= this.startLease())
    const lease = await pending
    if (lease.child.stdin.writableEnded) {
      // 先等上一把锁真正释放，再启动新的持锁进程。
      await lease.closed
      return this.acquireLease()
    }
    if (this.lease !== pending) throw new Error(busy)
    ++lease.holders
    return () => {
      if (--lease.holders === 0 && this.lease === pending) lease.child.stdin.end()
    }
  }

  private async startLease(): Promise<Lease> {
    const child = await this.spawnOperations().catch(error => {
      this.lease = undefined
      throw error
    })
    const closed = watchProcess(child)
    const reply = readReply(child, 10000)
    send(child, { action: 'lease' })
    const pending = this.lease
    void closed.then(() => {
      if (this.lease !== pending) return
      this.lease = undefined
      if (!child.stdin.writableEnded) void this.closeConnections()
    })
    try {
      await reply
      return { child, closed, holders: 0 }
    } catch (error) {
      child.stdin.end()
      throw error
    }
  }

  async reserveDesktop(): Promise<() => void> {
    if (!supported) return () => undefined
    if (this.active || !this.desktopAllowed()) throw new Error(busy)
    const release = await this.acquireLease()
    if (this.active || !this.desktopAllowed()) {
      release()
      throw new Error(busy)
    }
    return release
  }

  async operation<T>(action: string, input = {}): Promise<T> {
    const child = await this.spawnOperations()
    const closed = watchProcess(child)
    const reply = readReply<T>(child, action === 'unlock' || action === 'add' ? undefined : 20000)
    child.stdin.end(JSON.stringify({ action, ...input }) + '\n')
    try {
      return await reply
    } finally {
      await closed
    }
  }

  private async exclusive<T>(operation: () => Promise<T>): Promise<T> {
    if (this.active || this.desktopActive()) throw new Error(busy)
    this.systemOperation = true
    this.publish()
    let release: (() => void) | undefined
    try {
      release = await this.acquireLease()
      if (this.desktopActive()) throw new Error(busy)
      return await operation()
    } finally {
      release?.()
      this.systemOperation = false
      this.publish()
    }
  }

  async setMode(mode: LocalRdpMode): Promise<LocalRdpState> {
    if (mode === this.settings().mode) return this.state()
    await this.exclusive(async () => {
      patchConfigFile(this.configPath, { ...this.settings(), mode })
    })
    return this.state()
  }

  private requireLocalRdp(): Settings {
    const config = this.settings()
    if (config.mode !== multiUserMode) throw new Error('请先切换到本地多用户模式')
    return config
  }

  async addAccount(input: LocalRdpAccountInput): Promise<LocalRdpState> {
    await this.exclusive(async () => {
      const config = this.requireLocalRdp()
      const account = await this.operation<Pick<Channel, 'username' | 'sid'>>('add', input)
      const id = config.channels.find(channel => channel.sid === account.sid)?.id ?? randomUUID()
      const channels = config.channels.filter(channel => channel.id !== id)
      const channel = { id, username: account.username, sid: account.sid }
      if (!isChannel(channel)) throw new Error('无法验证通道用户')
      patchConfigFile(this.configPath, { ...config, channels: [...channels, channel] })
    })
    return this.state()
  }

  unlock<T>(confirm: () => Promise<boolean>): Promise<T> {
    return this.exclusive(async () => {
      this.requireLocalRdp()
      if (!(await confirm())) return this.operation('detect')
      return this.operation('unlock')
    })
  }

  async connect(id: string, owner: BrowserWindow): Promise<LocalRdpState> {
    if (!supported) throw new Error(unavailable)
    if (this.systemOperation || this.desktopActive()) throw new Error(busy)
    const channel = this.requireLocalRdp().channels.find(item => item.id === id)
    if (!channel) throw new Error('通道不存在')
    const existing = this.connections.get(id)
    if (existing && existing.phase !== 'error') {
      existing.window?.show()
      return this.state()
    }
    if ([...this.connections.values()].filter(item => item.phase !== 'error').length >= 8) {
      throw new Error('最多同时连接 8 个本地通道')
    }
    const executable = this.executable()
    if (!existsSync(executable)) throw new Error('当前安装包缺少 FreeRDP 原生运行时')
    let finish: () => void = () => undefined
    const done = new Promise<void>(resolve => {
      finish = resolve
    })
    const connection: Connection = { phase: 'connecting', done, finish }
    this.connections.set(id, connection)
    this.publish()
    try {
      connection.release = await this.acquireLease()
      this.requireLocalRdp()
      const credential = await this.operation<{
        username: string
        password: string
        port?: number
      }>('credential', { sid: channel.sid, username: channel.username })
      if (connection.phase !== 'connecting' || owner.isDestroyed()) {
        this.finishConnection(id, connection)
        return this.state()
      }
      const window = new BrowserWindow({
        parent: owner,
        title: `RDP · ${channel.username}`,
        width: 1080,
        height: 700,
        minWidth: 480,
        minHeight: 300,
        show: false,
        webPreferences: { sandbox: true, contextIsolation: true },
      })
      connection.window = window
      window.on('closed', () => this.stopConnection(connection))
      const child = spawn(executable, [], { stdio: 'pipe', windowsHide: true })
      connection.child = child
      const reader = createInterface({ input: child.stdout })
      const timer = setTimeout(() => {
        if (connection.phase === 'connecting') {
          connection.detail = 'FreeRDP 连接超时'
          connection.failed = true
          this.stopConnection(connection)
        }
      }, 45000)
      void watchProcess(child).then(() => {
        clearTimeout(timer)
        reader.close()
        this.finishConnection(id, connection)
      })
      reader.on('line', line => this.handleConnectionEvent(connection, line))
      const { width, height } = window.getContentBounds()
      send(child, {
        hwnd: window.getNativeWindowHandle().readBigUInt64LE().toString(),
        parentPid: process.pid,
        username: credential.username,
        password: credential.password,
        host: '127.0.0.2',
        port: credential.port ?? 3389,
        width,
        height,
      })
    } catch (error) {
      if (connection.phase !== 'disconnecting') {
        connection.detail = error instanceof Error ? error.message : 'FreeRDP 连接失败'
        connection.failed = true
      }
      this.stopConnection(connection)
      if (!connection.child) this.finishConnection(id, connection)
    }
    return this.state()
  }

  private handleConnectionEvent(connection: Connection, line: string): void {
    if (connection.phase === 'disconnecting') return
    try {
      const { state, detail } = JSON.parse(line) as { state: string; detail?: string }
      if (state === 'connected' && connection.phase === 'connecting') {
        connection.phase = 'connected'
        connection.window?.show()
      } else if (state === 'error') {
        connection.detail = typeof detail === 'string' ? detail.slice(0, 512) : 'FreeRDP 连接失败'
        connection.failed = true
        this.stopConnection(connection)
      } else if (state === 'disconnected') {
        this.stopConnection(connection)
      } else if (state === 'diagnostics' && typeof detail === 'string') {
        connection.detail = detail.slice(0, 8192)
      }
      this.publish()
    } catch {
      connection.detail = 'FreeRDP 宿主响应无效'
      connection.failed = true
      this.stopConnection(connection)
    }
  }

  private stopConnection(connection: Connection): void {
    if (connection.phase === 'error' || connection.phase === 'disconnecting') return
    connection.phase = 'disconnecting'
    connection.child?.stdin.end()
    if (connection.child) {
      const child = connection.child
      const timeout = setTimeout(() => child.kill(), 8000)
      void connection.done.then(() => clearTimeout(timeout))
    }
    this.publish()
  }

  private finishConnection(id: string, connection: Connection): void {
    connection.release?.()
    connection.release = undefined
    const detail = connection.detail
    const shouldReport = connection.phase !== 'disconnecting' || connection.failed
    if (shouldReport) {
      this.connections.set(id, {
        done: connection.done,
        finish: connection.finish,
        phase: 'error',
        detail: connection.failed ? detail : 'FreeRDP 宿主意外退出',
      })
    } else {
      this.connections.delete(id)
    }
    if (connection.window && !connection.window.isDestroyed()) connection.window.destroy()
    connection.finish()
    this.publish()
  }

  async disconnect(id: string): Promise<LocalRdpState> {
    const connection = this.connections.get(id)
    if (connection) {
      this.stopConnection(connection)
      await connection.done
    }
    return this.state()
  }

  async closeConnections(): Promise<boolean> {
    if (this.systemOperation) return false
    for (const connection of this.connections.values()) this.stopConnection(connection)
    await Promise.all([...this.connections.values()].map(connection => connection.done))
    return !this.hasConnections()
  }
}
