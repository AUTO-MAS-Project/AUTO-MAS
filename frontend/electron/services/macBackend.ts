// 源码后端使用独立进程组，Electron 通过私有 stdin 控制它的生命周期。
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'

interface MacLaunchOptions {
  source: string
  data: string
  python: string
  port: number
  env: NodeJS.ProcessEnv
}

interface Health {
  ready: boolean
  protocol: number
  version: string
  businessStatus: string
  backgroundError?: string
  businessMessage?: string
  startupActivation: string
}

export class MacActivationUnconfirmed extends Error {}
export const MAC_BACKEND_STOP_GRACE_MS = 30_000

export function launchMacBackend(options: MacLaunchOptions) {
  const { source, data, python, port, env } = options
  if (!Number.isInteger(port) || port < 1024 || port > 65535)
    throw new Error('macOS 桌面后端端口必须在 1024 到 65535 之间')
  mkdirSync(data, { recursive: true })
  const instance = randomUUID()
  const baseUrl = `http://127.0.0.1:${port}`
  const args = ['-B', '-s', '-u', join(source, 'main.py')]
  const child = spawn(python, args, {
    cwd: data,
    detached: true,
    stdio: ['pipe', 'pipe', 'pipe'],
    env: {
      ...env,
      AUTO_MAS_SUPERVISED: '1',
      AUTO_MAS_SUPERVISED_PORT: String(port),
      AUTO_MAS_DESKTOP_INSTANCE: instance,
      AUTO_MAS_DEFER_BUSINESS_START: '1',
      AUTO_MAS_MCP_WAIT_FOR_HOME: '1',
    },
  })
  let exited = false
  let ownedEndpoint = false
  let activationSent = false
  let exitReason = ''
  let logTail = ''
  child.stdin.on('error', error => {
    exitReason ||= error.message
  })
  for (const pipe of [child.stdout, child.stderr]) {
    pipe.setEncoding('utf8')
    pipe.on('data', (chunk: string) => {
      logTail = (logTail + chunk).slice(-16384)
    })
  }

  function signalGroup(signal: NodeJS.Signals) {
    if (!child.pid) return
    try {
      process.kill(-child.pid, signal)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ESRCH') throw error
    }
  }
  const spawned = new Promise<Error | undefined>(resolve => {
    child.once('spawn', () => resolve(undefined))
    child.once('error', error => {
      exitReason = error.message
      resolve(error)
    })
  })
  const finished = new Promise<void>(resolve => {
    child.once('exit', (code, signal) => {
      exited = true
      exitReason = signal ?? `exit ${code}`
      signalGroup('SIGKILL')
      // A detached descendant can keep its end open after Python exits.
      for (const pipe of child.stdio) pipe?.destroy()
      resolve()
    })
    // If spawn fails, Node emits error followed by close, without an exit event.
    child.once('close', () => {
      exited = true
      resolve()
    })
  })

  function readHealth() {
    return fetch(baseUrl + '/api/core/health', {
      signal: AbortSignal.timeout(2000),
      redirect: 'error',
    })
  }

  function sendControl(command: 'A' | 'Q'): Promise<void> {
    return new Promise((resolve, reject) => {
      child.stdin.write(command, error => (error ? reject(error) : resolve()))
    })
  }

  let stopping: Promise<void> | undefined
  async function shutdown() {
    const spawnError = await spawned
    if (spawnError || exited) return finished
    const timer = setTimeout(() => {
      if (!exited) signalGroup('SIGKILL')
    }, MAC_BACKEND_STOP_GRACE_MS)
    try {
      if (ownedEndpoint) {
        try {
          await Promise.race([sendControl('Q'), finished])
        } catch {
          if (!exited) signalGroup('SIGTERM')
        }
      } else {
        signalGroup('SIGTERM')
      }
      await finished
    } finally {
      clearTimeout(timer)
    }
  }

  async function waitReady(
    validateVersion: (version: string) => void,
    onProgress?: (message: string) => void,
    timeout = 180_000
  ) {
    const spawnError = await spawned
    if (spawnError) throw new Error(`无法启动后端：${spawnError.message}`)
    let deadline = Date.now() + (activationSent ? 10_000 : timeout)
    let previousMessage: string | undefined
    let nextActivation = 0
    while (!exited && !stopping && Date.now() < deadline) {
      let response: Response | undefined
      try {
        response = await readHealth()
      } catch {
        // The interpreter and ASGI app can take several seconds to load.
      }
      if (exited || stopping) break
      if (response) {
        if (response.headers.get('X-Auto-Mas-Instance') !== instance)
          throw new Error(`端口 ${port} 已被其他进程占用`)
        if (!response.ok) throw new Error(`读取后端健康状态失败（HTTP ${response.status}）`)
        const health = (await response.json()) as Health
        if (exited || stopping) break
        if (!health.ready || health.protocol !== 1) throw new Error('后端健康协议版本不匹配')
        if (!ownedEndpoint) {
          validateVersion(health.version)
          ownedEndpoint = true
          deadline = Date.now() + 30 * 60_000
        }
        if (health.businessMessage && health.businessMessage !== previousMessage) {
          previousMessage = health.businessMessage
          onProgress?.(previousMessage)
        }
        if (health.businessStatus === 'ready' && !stopping && !exited) {
          if (health.startupActivation === 'active') return
          if (health.startupActivation !== 'pending') throw new Error('后端已停止接受任务')
          // Activation is idempotent. Retry only while this same instance reports pending.
          if (Date.now() >= nextActivation) {
            nextActivation = Date.now() + 1000
            await sendControl('A')
            if (!activationSent) {
              activationSent = true
              deadline = Date.now() + 10_000
            }
          }
        } else if (!['starting', 'running', 'ready'].includes(health.businessStatus)) {
          throw new Error(health.backgroundError || `后端初始化失败（${health.businessStatus}）`)
        }
      }
      await delay(150)
    }
    if (activationSent && !exited && !stopping) {
      throw new MacActivationUnconfirmed('已发送放行请求，等待同一后端实例确认激活状态超时')
    }
    throw new Error(
      stopping ? '正在关闭后端' : exited ? `后端已退出（${exitReason}）` : '等待后端就绪超时'
    )
  }

  return {
    pid: child.pid,
    baseUrl,
    finished,
    waitReady,
    logs: () => logTail.trim(),
    stop: () => (stopping ??= shutdown()),
  }
}
