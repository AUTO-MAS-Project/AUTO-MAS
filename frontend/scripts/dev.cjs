const fs = require('node:fs')
const path = require('node:path')
const { createHash, randomUUID } = require('node:crypto')
const { spawn, spawnSync } = require('node:child_process')
const DEV_SERVER_URL = 'http://127.0.0.1:5173/'

// 仅复用开发者指定的便携包，不扫描下载目录，也不覆盖本地原生构建。
async function ensureDevelopmentRdp(root, env = process.env, platform = process.platform) {
  if (platform !== 'win32') return
  const output = path.join(root, 'build-native')
  const devFlag = (env.AUTO_MAS_LOCAL_RDP_DEV ?? '').trim().toLowerCase()
  if (
    devFlag === '1' ||
    devFlag === 'true' ||
    devFlag === 'yes' ||
    fs.existsSync(path.join(output, '.local-rdp-dev')) ||
    fs.existsSync(path.join(output, 'local-rdp', '.dev'))
  ) {
    console.log('[dev] 检测到本地 RDP 开发端标记，跳过自动复制与远端覆盖')
    return
  }
  const missing = ['rdp-wrapper', 'local-rdp'].filter(
    name => !fs.statSync(path.join(output, name), { throwIfNoEntry: false })?.isDirectory()
  )
  if (!missing.length) return

  const resources =
    env.AUTO_MAS_RDP_RESOURCES?.trim() ||
    spawnSync('git', ['config', '--local', '--get', 'automas.rdpResources'], {
      cwd: root,
      encoding: 'utf8',
      windowsHide: true,
    }).stdout?.trim()
  if (!resources || !path.isAbsolute(resources)) {
    console.warn(
      '[dev] 缺少 ' +
        missing.join(', ') +
        '，可用 git config --local automas.rdpResources 指定便携包 resources 绝对路径'
    )
    return
  }

  for (const name of missing) {
    const source = path.join(resources, name)
    const target = path.join(output, name)
    const staging = path.join(output, '.' + name + '-' + randomUUID())
    try {
      const files =
        name === 'rdp-wrapper'
          ? ['manifest.json', 'rdpwrap.dll', 'rdpwrap.ini', 'LICENSE.txt']
          : ['auto-mas-local-rdp.exe', 'ycn_rdp.dll']
      for (const file of files) {
        if (!fs.statSync(path.join(source, file)).isFile()) throw new Error('无效文件：' + file)
      }
      // 整份复制成功后才发布，避免中断后留下半个目录，导致下次启动跳过。
      fs.mkdirSync(output, { recursive: true })
      fs.cpSync(source, staging, { recursive: true, force: false, errorOnExist: true })
      // Windows 刚复制的 DLL 可能短暂被占用，等文件释放后再重命名。
      for (let attempt = 0; ; attempt++) {
        try {
          await fs.promises.rename(staging, target)
          break
        } catch (error) {
          if (
            fs.existsSync(target) ||
            attempt >= 4 ||
            !['EPERM', 'EBUSY', 'EACCES'].includes(error.code)
          )
            throw error
          await new Promise(resolve => setTimeout(resolve, 100 * (attempt + 1)))
        }
      }
      console.log('[dev] 已复制 ' + source + ' 到 ' + target)
    } catch (error) {
      console.warn('[dev] 无法准备 ' + name + '：', error.message)
    } finally {
      await fs.promises.rm(staging, { recursive: true, force: true, maxRetries: 3 })
    }
  }
}

async function ensureDevelopmentRuntime(
  root,
  env = process.env,
  platform = process.platform,
  signal,
  arch = process.arch
) {
  if (platform === 'darwin') {
    if (arch !== 'arm64')
      throw new Error(
        '此 Runtime 需要 Apple Silicon；Intel Mac 请使用 vp run backend 和 vp run dev:frontend。'
      )
    const runtimePath = env.AUTO_MAS_RUNTIME_EXE?.trim()
    if (!runtimePath) return // Electron 两个开发入口共用默认 Runtime 定位。
    try {
      fs.accessSync(runtimePath, fs.constants.X_OK)
      if (!fs.statSync(runtimePath).isFile()) throw new Error('not a file')
    } catch {
      throw new Error(
        '请安装支持 Apple Silicon 的 AUTO-MAS Runtime，或通过 AUTO_MAS_RUNTIME_EXE 指定其可执行文件。'
      )
    }
    env.AUTO_MAS_RUNTIME_EXE = path.resolve(runtimePath)
    return
  }
  if (env.AUTO_MAS_RUNTIME_EXE?.trim()) return
  if (platform !== 'win32') {
    throw new Error('Runtime 仅提供 Windows 版本；其他系统请使用 vp run backend 和 vp run dev:frontend')
  }

  const version = fs.readFileSync(path.join(root, '../res/runtime-version.txt'), 'utf8').trim()
  if (!/^v\d+(\.\d+)*([-+][0-9A-Za-z.-]+)?$/.test(version)) {
    throw new Error(`Runtime 版本格式无效：${version}`)
  }
  const directory = path.join(root, 'node_modules', '.cache', 'auto-mas-runtime', version)
  const runtimePath = path.join(directory, 'auto-mas-runtime.exe')
  if (fs.existsSync(runtimePath)) {
    env.AUTO_MAS_RUNTIME_EXE = runtimePath
    return
  }

  const asset = `auto-mas-runtime-${version}.exe`
  const repo = 'AUTO-MAS-Project/AUTO-MAS-Runtime'
  const cnbRelease = `https://cnb.cool/${repo}/-/releases/download/${version}`
  const githubRelease = `https://github.com/${repo}/releases/download/${version}`
  // 校验清单只从项目可控的 CNB / GitHub 获取，避免第三方代理篡改哈希真源。
  const sumsSources = [
    { name: 'CNB', url: `${cnbRelease}/SHA256SUMS.txt` },
    { name: 'GitHub', url: `${githubRelease}/SHA256SUMS.txt` },
  ]
  const binarySources = [
    { name: 'CNB', url: `${cnbRelease}/${asset}` },
    { name: 'gh-proxy (Cloudflare)', url: `https://gh-proxy.com/${githubRelease}/${asset}` },
    { name: 'gh-proxy (Fastly)', url: `https://cdn.gh-proxy.com/${githubRelease}/${asset}` },
    { name: 'gh-proxy (EdgeOne)', url: `https://edgeone.gh-proxy.com/${githubRelease}/${asset}` },
    { name: 'GitHub', url: `${githubRelease}/${asset}` },
  ]

  function describeDownloadError(error, timeoutMs) {
    if (error?.name === 'TimeoutError') return `超过 ${Math.ceil(timeoutMs / 1000)} 秒未完成`
    return error instanceof Error ? error.message : String(error)
  }

  async function download(url, timeoutMs) {
    const timeout = AbortSignal.timeout(timeoutMs)
    const response = await fetch(url, {
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    return response
  }

  console.log(`[dev] 正在下载 Runtime ${version}…`)
  let checksum
  const sumsErrors = []
  for (let i = 0; i < sumsSources.length; i += 1) {
    const source = sumsSources[i]
    try {
      const sums = await (await download(source.url, 15_000)).text()
      const parsed = sums
        .split(/\r?\n/)
        .map(line => line.match(/^([\da-fA-F]{64})\s+\*?(.+?)\s*$/))
        .find(match => match?.[2] === asset)?.[1]
        ?.toLowerCase()
      if (!parsed) throw new Error(`SHA256SUMS.txt 中找不到 ${asset}`)
      checksum = parsed
      break
    } catch (error) {
      if (signal?.aborted) throw error
      const detail = describeDownloadError(error, 15_000)
      sumsErrors.push(`${source.name}: ${detail}`)
      if (i < sumsSources.length - 1) {
        console.warn(`[dev] 从 ${source.name} 获取校验清单失败（${detail}），尝试备用源…`)
      }
    }
  }
  if (!checksum) {
    throw new Error(
      `无法获取 Runtime ${version} 校验清单（${sumsErrors.join('；')}）。` +
        `请检查网络，或手动下载后设置 AUTO_MAS_RUNTIME_EXE 指向该文件。`
    )
  }

  let binary
  const binaryErrors = []
  for (let i = 0; i < binarySources.length; i += 1) {
    const source = binarySources[i]
    try {
      const candidate = Buffer.from(await (await download(source.url, 60_000)).arrayBuffer())
      if (createHash('sha256').update(candidate).digest('hex') !== checksum) {
        throw new Error(`Runtime SHA-256 校验失败：${asset}`)
      }
      binary = candidate
      console.log(`[dev] 已从 ${source.name} 获取并校验 Runtime ${version}`)
      break
    } catch (error) {
      if (signal?.aborted) throw error
      const detail = describeDownloadError(error, 60_000)
      binaryErrors.push(`${source.name}: ${detail}`)
      if (i < binarySources.length - 1) {
        console.warn(`[dev] 从 ${source.name} 下载 Runtime 失败（${detail}），尝试备用源…`)
      }
    }
  }
  if (!binary) {
    throw new Error(
      `无法下载 Runtime ${version}（${binaryErrors.join('；')}）。` +
        `请检查网络，或手动下载后设置 AUTO_MAS_RUNTIME_EXE 指向该文件。`
    )
  }

  fs.mkdirSync(directory, { recursive: true })
  const temporary = path.join(directory, `.${randomUUID()}.tmp`)
  try {
    fs.writeFileSync(temporary, binary, { flag: 'wx' })
    fs.renameSync(temporary, runtimePath)
  } finally {
    fs.rmSync(temporary, { force: true })
  }
  env.AUTO_MAS_RUNTIME_EXE = runtimePath
  console.log(`[dev] Runtime ${version} 已准备完成`)
}

function buildDesktopEnvironment(baseEnv = process.env, preloadFile = __filename) {
  const env = { ...baseEnv }
  // VS Code / Cursor / Antigravity 等宿主 IDE 可能向子终端注入 ELECTRON_RUN_AS_NODE=1
  // （Windows 下环境变量名不区分大小写，复制为普通 JS 对象后须按小写匹配删除），
  // 否则 Electron 会以纯 Node 模式启动并使 require('electron').app 为 undefined。
  for (const key of Object.keys(env)) {
    if (key.toLowerCase() === 'electron_run_as_node') delete env[key]
  }
  env.VITE_DEV_SERVER_URL = DEV_SERVER_URL
  env.NODE_OPTIONS = `${baseEnv.NODE_OPTIONS ?? ''} --require "${preloadFile.replaceAll('\\', '/')}"`
  return env
}

if (typeof module !== 'undefined')
  module.exports = { ensureDevelopmentRdp, ensureDevelopmentRuntime, buildDesktopEnvironment }

if (process.versions.electron && process.type === 'browser') {
  let electron
  let stopping = false
  let relaunchPending = false
  let quitEvent
  let releasePage
  const pageReady = new Promise(resolve => {
    releasePage = resolve
  })
  // 开发启动器退出时也走应用原有的 Runtime 协调退出。
  const quit = () => {
    stopping = true
    relaunchPending = false
    releasePage()
    electron?.app.quit()
  }
  process.on('message', message => {
    if (message === 'auto-mas-dev-quit') quit()
    if (message === 'auto-mas-dev-vite-ready') releasePage()
    if (message === 'auto-mas-dev-relaunch-accepted' && relaunchPending) {
      relaunchPending = false
      electron?.app.quit()
    }
  })
  process.on('disconnect', quit)
  // 预加载早于 Electron 内置模块可用，等应用首次正常导入后再接入。
  const Module = require('node:module')
  const load = Module._load
  Module._load = function (request, ...args) {
    const result = load.call(this, request, ...args)
    if (request === 'electron' && result.app && !electron) {
      electron = result
      electron.app.on('before-quit', event => {
        if (relaunchPending) event.preventDefault()
      })
      electron.app.on('will-quit', event => {
        quitEvent = event
      })
      electron.app.relaunch = options => {
        if (stopping) return
        relaunchPending = true
        // 定时唤醒也在 will-quit 提交重启，须等启动器接收后再退出。
        quitEvent?.preventDefault()
        process.send({ type: 'auto-mas-dev-relaunch', options }, error => {
          if (error) quit()
        })
      }
      const loadURL = electron.BrowserWindow.prototype.loadURL
      electron.BrowserWindow.prototype.loadURL = function (url, ...options) {
        if (!url.startsWith(DEV_SERVER_URL)) return loadURL.call(this, url, ...options)
        const loading = pageReady.then(() => {
          if (stopping)
            throw Object.assign(new Error('开发页面加载已取消'), { code: 'ERR_ABORTED' })
          return loadURL.call(this, url, ...options)
        })
        void loading.catch(() => {})
        return loading
      }
      if (stopping) electron.app.quit()
    }
    return result
  }
  process.send?.('auto-mas-dev-connect')
} else if (process.connected && path.basename(process.argv[1] ?? '') === 'tsc') {
  // 启动器被直接终止时，watch 也随 IPC 断连退出。
  process.once('disconnect', () => process.exit())
} else if (require.main === module) {
  const root = path.resolve(__dirname, '..')
  process.chdir(root)
  let server
  let watcher
  let desktop
  let backend
  let typechecker
  let closing = false
  let resourcesClosed = false
  let serverStart
  const runtimeDownload = new AbortController()

  async function close(code = 0) {
    process.exitCode = Math.max(process.exitCode ?? 0, code)
    closing = true
    runtimeDownload.abort()
    typechecker?.kill()
    if (desktop && desktop.exitCode === null && desktop.signalCode === null) {
      if (desktop.connected) desktop.send('auto-mas-dev-quit')
      return
    }
    if (resourcesClosed) return
    resourcesClosed = true
    if (backend) await require('./mac-worktree.cjs').stopWorktreeBackend(backend)
    await serverStart?.catch(() => {})
    await Promise.allSettled([server?.close(), watcher?.close()])
  }

  process.on('SIGINT', () => void close())
  process.on('SIGTERM', () => void close())

  async function main() {
    await ensureDevelopmentRdp(root)
    const repo = path.dirname(root)
    const sharedPython =
      process.platform === 'darwin' && !process.argv.includes('--connect-existing-backend')
        ? require('./mac-worktree.cjs').worktreePython(repo, process.env)
        : undefined
    if (sharedPython) {
      process.argv.push('--connect-existing-backend')
    } else if (!process.argv.includes('--connect-existing-backend')) {
      try {
        await ensureDevelopmentRuntime(root, process.env, process.platform, runtimeDownload.signal)
      } catch (error) {
        if (!runtimeDownload.signal.aborted) throw error
        return
      }
      if (closing) return
    }
    // 先拒绝已占用端口；页面仍只在本次 Vite 真正监听成功后放行。
    await new Promise((resolve, reject) => {
      const probe = require('node:net').createServer()
      probe.once('error', reject)
      probe.listen(5173, '127.0.0.1', () => probe.close(resolve))
    })
    const { watch } = await import('vite/rolldown')
    if (closing) return
    const mainEntry = path.resolve('electron/main.ts')
    const started = performance.now()
    watcher = watch({
      input: mainEntry,
      plugins: [
        {
          name: 'electron-entrypoints',
          buildStart() {
            // 独立 preload 没有 import 边，目录变化也必须触发入口重新发现。
            this.addWatchFile(path.resolve('electron'))
            for (const entry of fs.readdirSync('electron', {
              recursive: true,
              withFileTypes: true,
            })) {
              const filename = path.resolve(entry.parentPath, entry.name)
              if (entry.isDirectory()) this.addWatchFile(filename)
              else if (
                filename !== mainEntry &&
                entry.name.endsWith('.ts') &&
                !entry.name.endsWith('.test.ts') &&
                !entry.name.endsWith('.d.ts')
              ) {
                this.emitFile({ type: 'chunk', id: filename })
              }
            }
          },
        },
      ],
      external: id => id.endsWith('.node') || (!id.startsWith('.') && !path.isAbsolute(id)),
      platform: 'node',
      treeshake: false,
      preserveEntrySignatures: 'strict',
      output: {
        dir: 'dist-electron',
        format: 'cjs',
        exports: 'named',
        preserveModules: true,
        preserveModulesRoot: 'electron',
        entryFileNames: '[name].js',
      },
    })
    const compiled = new Promise((resolve, reject) => {
      watcher.on('event', event => {
        if (event.code === 'BUNDLE_END') {
          console.log(`[dev] Electron compiled in ${event.duration} ms`)
          void event.result.close().then(resolve, reject)
        } else if (event.code === 'ERROR') {
          console.error(event.error)
          reject(event.error)
        }
      })
    })
    await compiled
    if (closing) return
    console.log(`[dev] Electron launch ready in ${(performance.now() - started).toFixed(0)} ms`)
    const releasePage = () => {
      if (server?.resolvedUrls?.local.includes(DEV_SERVER_URL) && desktop?.connected)
        desktop.send('auto-mas-dev-vite-ready')
    }
    function launchDesktop(options) {
      const child = spawn(
        options?.execPath ?? require('electron'),
        options?.args ?? ['.', ...process.argv.slice(2)],
        {
          cwd: root,
          // Windows 下隐藏 Electron 进程会让主窗口首次 show() 失效。
          windowsHide: false,
          stdio: ['inherit', 'inherit', 'inherit', 'ipc'],
          env: buildDesktopEnvironment(process.env, __filename),
        }
      )
      desktop = child
      let relaunchRequested = false
      let relaunchOptions
      child.once('close', (code, signal) => {
        if (desktop !== child) return
        desktop = undefined
        if (relaunchRequested && !closing && code === 0 && !signal) launchDesktop(relaunchOptions)
        else void close(code ?? 1)
      })
      child.once('error', error => {
        if (desktop !== child) return
        console.error(error)
        desktop = undefined
        void close(1)
      })
      child.on('message', message => {
        if (desktop !== child) return
        if (message === 'auto-mas-dev-connect') releasePage()
        if (message?.type === 'auto-mas-dev-relaunch' && !closing) {
          relaunchRequested = true
          relaunchOptions = message.options
          child.send('auto-mas-dev-relaunch-accepted')
        }
      })
    }
    if (sharedPython) {
      const worktree = require('./mac-worktree.cjs')
      const port = worktree.validateWorktreePort(Number(process.env.AUTO_MAS_HTTP_PORT || 36164))
      const probe = require('node:net').createServer()
      await new Promise((resolve, reject) => {
        probe.once('error', reject)
        probe.listen(port, '127.0.0.1', () => probe.close(resolve))
      })
      if (closing) return
      backend = worktree.startWorktreeBackend(repo, sharedPython, port)
      backend.once('error', error => {
        console.error(error)
        void close(1)
      })
      backend.once('exit', () => {
        if (!closing) void close(1)
      })
      await worktree.waitWorktreeBackend(backend, port, runtimeDownload.signal)
      if (closing) return
    }
    launchDesktop()
    serverStart = import('vite')
      .then(({ createServer }) =>
        createServer({
          server: { warmup: { clientFiles: ['./src/main.ts', './src/modules/home/Home.vue'] } },
        })
      )
      .then(async vite => {
        server = vite
        await vite.listen()
        if (!vite.resolvedUrls.local.includes(DEV_SERVER_URL))
          throw new Error('Vite 开发地址与入口不一致')
        vite.printUrls()
        releasePage()
      })
    await serverStart
    if (closing) return
    // 类型检查不阻塞启动，也不与 Rolldown 争写 dist-electron。
    typechecker = spawn(
      process.execPath,
      [
        '--require',
        __filename,
        require.resolve('typescript/bin/tsc'),
        '-p',
        'tsconfig.electron.json',
        '--noEmit',
        '--watch',
        '--preserveWatchOutput',
      ],
      { cwd: root, windowsHide: true, stdio: ['inherit', 'inherit', 'inherit', 'ipc'] }
    )
    typechecker.once('error', error => {
      console.error(error)
      void close(1)
    })
    typechecker.once('exit', (code, signal) => {
      if (!closing) {
        console.error(`[dev] Electron 类型检查意外退出 (${code ?? signal})`)
        void close(1)
      }
    })
  }

  void main().catch(error => {
    console.error(error)
    void close(1)
  })
}
