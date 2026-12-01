// 源码后端使用独立进程组，Electron 通过私有 stdin 控制它的生命周期。
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { mkdirSync } from 'node:fs'
import { get, type IncomingMessage } from 'node:http'
import { join } from 'node:path'
import { json } from 'node:stream/consumers'
import { setTimeout as delay } from 'node:timers/promises'
import {
  BACKEND_SHUTDOWN_SECONDS,
  BUSINESS_READY_TIMEOUT_MS,
  RUNTIME_READY_TIMEOUT_MS,
  formatStartupLogs,
  isBackendBusinessReady,
  type BackendBusinessHealth,
} from './backendSupervision'

interface MacLaunchOptions {
  source: string
  data: string
  python: string
  port: number
  env: NodeJS.ProcessEnv
  onWarning: (message: string) => void
}

interface Health extends BackendBusinessHealth {
  ready: boolean
  protocol: number
  version: string
  startupActivation: string
}

export class MacActivationUnconfirmed extends Error {}

export function launchMacBackend(options: MacLaunchOptions) {
  const { source, data, python, port, env } = options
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
    },
  })
  let exited = false
  let ownedEndpoint = false
  let activationSent = false
  let exitReason = ''
  const logTails = { stdout: '', stderr: '' }
  child.stdin.on('error', error => {
    exitReason ||= error.message
  })
  for (const stream of ['stdout', 'stderr'] as const) {
    const pipe = child[stream]
    pipe.setEncoding('utf8')
    pipe.on('data', (chunk: string) => {
      logTails[stream] = (logTails[stream] + chunk).slice(-16384)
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

  function readHealth(): Promise<IncomingMessage> {
    // 本地实例身份探测直接连接回环地址，绕过 shell 代理，也不跟随重定向。
    return new Promise((resolve, reject) => {
      get(
        baseUrl + '/api/core/health',
        { agent: false, signal: AbortSignal.timeout(2000) },
        resolve
      ).once('error', reject)
    })
  }

  function sendControl(command: 'A' | 'Q'): Promise<void> {
    return new Promise((resolve, reject) => {
      child.stdin.write(command, error => (error ? reject(error) : resolve()))
    })
  }

  let stopping: Promise<{ success: boolean; error?: string }> | undefined
  async function shutdown() {
    const spawnError = await spawned
    if (spawnError || exited) {
      await finished
      return { success: true }
    }
    let error: string | undefined
    const timer = setTimeout(() => {
      if (exited) return
      error = '后端未能在清理期限内退出，已强制结束进程组'
      options.onWarning(error)
      signalGroup('SIGKILL')
    }, BACKEND_SHUTDOWN_SECONDS * 1000)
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
    return error ? { success: false, error } : { success: true }
  }

  async function waitReady(
    validateVersion: (version: string) => void,
    onProgress?: (message: string) => void,
    timeout = RUNTIME_READY_TIMEOUT_MS
  ) {
    const spawnError = await spawned
    if (spawnError) throw new Error(`无法启动后端：${spawnError.message}`)
    let deadline = Date.now() + (activationSent ? 10_000 : timeout)
    let previousMessage: string | undefined
    let nextActivation = 0
    while (!exited && !stopping && Date.now() < deadline) {
      let response: IncomingMessage | undefined
      try {
        response = await readHealth()
      } catch {
        // The interpreter and ASGI app can take several seconds to load.
      }
      if (exited || stopping) {
        response?.destroy()
        break
      }
      if (response) {
        if (response.headers['x-auto-mas-instance'] !== instance) {
          response.destroy()
          throw new Error(`端口 ${port} 已被其他进程占用`)
        }
        if (response.statusCode !== 200) {
          response.destroy()
          throw new Error(`读取后端健康状态失败（HTTP ${response.statusCode}）`)
        }
        const health = (await json(response)) as Health
        if (exited || stopping) break
        if (!health.ready || health.protocol !== 1) throw new Error('后端健康协议版本不匹配')
        if (!ownedEndpoint) {
          validateVersion(health.version)
          ownedEndpoint = true
          deadline = Date.now() + BUSINESS_READY_TIMEOUT_MS
        }
        if (health.businessMessage && health.businessMessage !== previousMessage) {
          previousMessage = health.businessMessage
          onProgress?.(previousMessage)
          if (exited || stopping) break
        }
        if (isBackendBusinessReady(health)) {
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
    get pid() {
      return child.pid
    },
    baseUrl,
    finished,
    waitReady,
    logs: () => formatStartupLogs([logTails.stdout], [logTails.stderr]),
    stop: () => (stopping ??= shutdown()),
  }
}
