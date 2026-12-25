const fs = require('node:fs')
const path = require('node:path')
const { spawn, spawnSync } = require('node:child_process')

// Runtime 拒绝链接的 .venv。仅在没有本地实体环境的 Mac 工作树中，复用主检出的解释器。
function worktreePython(repo, env) {
  if (env.AUTO_MAS_RUNTIME_EXE?.trim() || env.AUTO_MAS_BACKEND_REPO?.trim()) return
  const local = fs.lstatSync(path.join(repo, '.venv'), { throwIfNoEntry: false })
  if (local?.isDirectory()) return
  if (!fs.statSync(path.join(repo, '.git'), { throwIfNoEntry: false })?.isFile()) return
  let base = env.UV_PROJECT_ENVIRONMENT?.trim()
  if (!base) {
    const git = spawnSync('git', ['rev-parse', '--path-format=absolute', '--git-common-dir'], {
      cwd: repo,
      encoding: 'utf8',
    })
    if (git.status !== 0) throw new Error('无法定位主检出，请指定 UV_PROJECT_ENVIRONMENT')
    base = path.join(path.dirname(git.stdout.trim()), '.venv')
  }
  const python = path.resolve(repo, base, 'bin/python')
  fs.accessSync(python, fs.constants.X_OK)
  return python
}

function validateWorktreePort(port) {
  if (!Number.isInteger(port) || port < 1024 || port > 65535 || port === 36163)
    throw new Error('开发后端端口无效或为生产端口')
  return port
}

function startWorktreeBackend(repo, python, port) {
  validateWorktreePort(port)
  const check = spawnSync(python, ['-s', 'scripts/mac_worktree.py', '--check'], {
    cwd: repo,
    stdio: 'inherit',
  })
  if (check.status !== 0) throw new Error('共享 Python 环境与当前工作树不兼容')
  return spawn(python, ['-s', '-u', 'scripts/mac_worktree.py'], {
    cwd: repo,
    detached: true,
    stdio: ['pipe', 'inherit', 'inherit'],
    env: {
      ...process.env,
      AUTO_MAS_ENV: 'development',
      AUTO_MAS_SUPERVISED: undefined,
      AUTO_MAS_SUPERVISED_PORT: undefined,
      AUTO_MAS_DEFER_BUSINESS_START: undefined,
      AUTO_MAS_APP_ROOT: undefined,
      AUTO_MAS_HTTP_PORT: String(port),
    },
  })
}

async function waitWorktreeBackend(child, port, signal) {
  const deadline = Date.now() + 120000
  while (!signal.aborted && child.exitCode === null && child.signalCode === null) {
    if (Date.now() >= deadline) throw new Error('工作树后端启动超时')
    try {
      const response = await fetch(`http://127.0.0.1:${port}/api/core/health`, {
        signal: AbortSignal.any([signal, AbortSignal.timeout(1500)]),
        redirect: 'error',
      })
      if (response.ok && (await response.json()).ready) return
    } catch (error) {
      if (signal.aborted) return
      if (error.cause?.code !== 'ECONNREFUSED' && error.name !== 'TimeoutError') throw error
    }
    await new Promise(resolve => setTimeout(resolve, 200))
  }
}
// 保持 stdin 打开直到后端落盘退出。只有超时才关闭管道，让看门狗回收进程组。
async function stopWorktreeBackend(child, timeout = 30000) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return
  await new Promise(resolve => {
    const timer = setTimeout(() => {
      console.warn('[dev] 后端退出超时，回收工作树进程组')
      child.stdin.destroy()
      try {
        process.kill(-child.pid, 'SIGKILL')
      } catch (error) {
        if (error.code !== 'ESRCH') console.error(error)
      }
    }, timeout)
    child.once('exit', () => {
      clearTimeout(timer)
      resolve()
    })
    child.kill('SIGTERM')
  })
}

module.exports = {
  validateWorktreePort,
  stopWorktreeBackend,
  worktreePython,
  startWorktreeBackend,
  waitWorktreeBackend,
}
