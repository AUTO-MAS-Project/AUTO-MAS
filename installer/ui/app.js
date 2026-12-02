import { loadAnimationAssets, UpdateInstallAnimationEngine } from './animationEngine.js'

const I18N = {
  zh: {
    titleInstall: 'AUTO-MAS 安装向导',
    titleUpdate: 'AUTO-MAS 更新安装向导',
    titleUninstall: 'AUTO-MAS 卸载向导',
    subtitleFresh: '独立安装至本机目录，覆盖更新时自动保留配置与数据',
    subtitleUpgrade: '检测到旧版本，本次将覆盖更新并保留用户数据',
    subtitleIncremental: '增量快速更新，仅替换变更文件并保留用户数据',
    subtitleUninstall: '移除 AUTO-MAS 程序与系统快捷方式',
    tagIncremental: '增量更新',
    stepWelcome: '许可协议',
    stepOptions: '安装选项',
    stepInstalling: '正在安装',
    stepFinished: '完成',
    welcomeHeading: ver => `欢迎安装 AUTO-MAS ${ver}`,
    welcomeDesc: '此向导将引导您完成 AUTO-MAS 的安装与更新。继续前请先阅读以下开源许可协议：',
    licenseAgree: '我已阅读并同意《GNU AGPL v3 开源许可协议》',
    optionsHeading: '选择目标位置与附加任务',
    optionsDesc: '安装程序将把 AUTO-MAS 安装到以下目录；如已存在旧版，将自动覆盖更新程序并保留用户数据。',
    upgradeBanner: dir => `检测到目标目录已有 AUTO-MAS（${dir}），将继续覆盖更新并保留配置、日志与数据目录。`,
    lblInstallDir: '目标安装目录',
    browse: '浏览…',
    spaceHint: (bytes, count) => `安装内容 ${formatBytes(bytes)} · ${count.toLocaleString()} 个文件`,
    lblTasks: '附加任务',
    desktopIcon: '创建桌面快捷方式',
    startMenu: '在开始菜单中创建程序快捷方式',
    forceClose: '安装前自动关闭正在运行的旧版本 AUTO-MAS',
    launchAfter: '安装完成后立即启动 AUTO-MAS',
    finishLaunch: '完成向导后立即启动 AUTO-MAS',
    finishTitle: ver => `AUTO-MAS ${ver} 安装完成`,
    finishPath: dir => `已安装至：${dir}`,
    writingPrefix: file => `正在写入：${file}`,
    preparing: '正在准备安装…',
    cancelling: '正在取消安装并回滚…',
    cancelled: '已取消安装，原有文件未受影响。',
    btnCancel: '取消',
    btnCancelInstall: '取消安装',
    btnPrev: '上一步',
    btnNext: '下一步',
    btnInstall: '开始安装',
    btnRetry: '重试',
    btnBackOptions: '返回安装选项',
    btnClose: '关闭',
    btnFinish: '完成',
    uninstallHeading: '卸载 AUTO-MAS',
    uninstallDesc: '将从以下目录卸载 AUTO-MAS 并清理相关快捷方式与系统卸载项：',
    lblUninstallDir: '目标目录',
    removeUserdata: '同时删除安装目录中的全部文件（含配置与数据）',
    btnUninstall: '开始卸载',
    uninstalling: '正在卸载 AUTO-MAS…',
    uninstallDone: 'AUTO-MAS 已卸载完成。',
  },
  en: {
    titleInstall: 'AUTO-MAS Setup',
    titleUpdate: 'AUTO-MAS Update Installer',
    titleUninstall: 'Uninstall AUTO-MAS',
    subtitleFresh: 'Installs AUTO-MAS locally and preserves user data on upgrades',
    subtitleUpgrade: 'Existing installation detected; user data will be preserved',
    subtitleIncremental: 'Fast incremental update preserving user data',
    subtitleUninstall: 'Remove AUTO-MAS program files and shortcuts',
    tagIncremental: 'Incremental',
    stepWelcome: 'License',
    stepOptions: 'Options',
    stepInstalling: 'Installing',
    stepFinished: 'Finish',
    welcomeHeading: ver => `Welcome to AUTO-MAS ${ver} Setup`,
    welcomeDesc: 'This wizard guides you through installing or updating AUTO-MAS. Please review the license:',
    licenseAgree: 'I have read and accept the GNU AGPL v3 License',
    optionsHeading: 'Destination & Additional Tasks',
    optionsDesc: 'AUTO-MAS will be installed to the folder below. Existing configurations and user data are preserved on upgrade.',
    upgradeBanner: dir => `Existing AUTO-MAS detected at ${dir}. Upgrading in place while preserving user data.`,
    lblInstallDir: 'Destination Folder',
    browse: 'Browse…',
    spaceHint: (bytes, count) => `Payload ${formatBytes(bytes)} · ${count.toLocaleString()} files`,
    lblTasks: 'Additional Tasks',
    desktopIcon: 'Create a desktop shortcut',
    startMenu: 'Create a Start Menu shortcut',
    forceClose: 'Close running AUTO-MAS instances before installing',
    launchAfter: 'Launch AUTO-MAS after installation completes',
    finishLaunch: 'Launch AUTO-MAS now',
    finishTitle: ver => `AUTO-MAS ${ver} Setup Complete`,
    finishPath: dir => `Installed to: ${dir}`,
    writingPrefix: file => `Writing: ${file}`,
    preparing: 'Preparing installation…',
    cancelling: 'Cancelling and rolling back…',
    cancelled: 'Installation cancelled. Existing files were left intact.',
    btnCancel: 'Cancel',
    btnCancelInstall: 'Cancel Setup',
    btnPrev: 'Back',
    btnNext: 'Next',
    btnInstall: 'Install',
    btnRetry: 'Retry',
    btnBackOptions: 'Back to Options',
    btnClose: 'Close',
    btnFinish: 'Finish',
    uninstallHeading: 'Uninstall AUTO-MAS',
    uninstallDesc: 'This will remove AUTO-MAS, its shortcuts, and its uninstall registration:',
    lblUninstallDir: 'Install Directory',
    removeUserdata: 'Remove all files in the installation directory (including configs and data)',
    btnUninstall: 'Uninstall',
    uninstalling: 'Uninstalling AUTO-MAS…',
    uninstallDone: 'AUTO-MAS has been uninstalled.',
  },
}

const DEFAULT_LICENSE_SUMMARY = [
  'AUTO-MAS — GNU Affero General Public License v3.0 (AGPL-3.0)',
  '',
  '1. This program is free software under the GNU AGPL v3.0 license.',
  '2. Setup installs AUTO-MAS binaries, resources, and optional shortcuts into the chosen folder without bundled third-party software.',
  '3. When upgrading an existing installation, user configuration and data directories are preserved.',
].join('\n')

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let v = bytes
  let idx = 0
  while (v >= 1024 && idx < units.length - 1) {
    v /= 1024
    idx++
  }
  return `${v.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`
}

const state = {
  lang: 'zh',
  version: 'v0.0.0',
  licenseText: DEFAULT_LICENSE_SUMMARY,
  installDir: 'C:\\Program Files\\AUTO-MAS',
  existingInstallDetected: false,
  payloadBytes: 0,
  fileCount: 0,
  silent: false,
  noCancel: false,
  uninstallMode: false,
  /** @type {'full' | 'incremental'} */
  installMode: 'full',
  step: 'welcome', // welcome | options | installing | finished | uninstall
  progress: 0,
  status: 'idle', // idle | downloading | cancelling | completed | failed
  stageTitle: '',
  currentFile: '',
  bytesWritten: 0,
  totalBytes: 0,
  speedBytesPerSec: 0,
  error: '',
  cancelled: false,
  busy: false,
  cancelling: false,
  finaleReached: false,
  uninstallBusy: false,
  uninstallDone: false,
  uninstallError: '',
  createDesktopIcon: false,
  createStartMenu: true,
  forceCloseRunning: true,
  launchAfterFinish: true,
}

const $ = id => document.getElementById(id)

function postToHost(payload) {
  if (window.ipc && typeof window.ipc.postMessage === 'function') {
    window.ipc.postMessage(JSON.stringify(payload))
    return true
  }
  return false
}

function t() {
  return I18N[state.lang] || I18N.zh
}

// Animation canvas setup
const engine = new UpdateInstallAnimationEngine()
let animStarted = false
let lastRafTime = 0
let silentFinishTimer = null

function isDarkMode() {
  return (
    document.documentElement.classList.contains('dark') ||
    (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches)
  )
}

function syncCanvasSize() {
  const canvas = $('anim-canvas')
  if (!canvas || !canvas.parentElement) return
  const dpr = Math.min(window.devicePixelRatio || 1, 2)
  const w = Math.max(320, Math.min(540, Math.round(canvas.parentElement.clientWidth || 540)))
  const h = Math.round((w * 216) / 540)
  const rw = Math.round(w * dpr)
  const rh = Math.round(h * dpr)
  if (canvas.width !== rw || canvas.height !== rh) {
    canvas.width = rw
    canvas.height = rh
    canvas.style.width = `${w}px`
    canvas.style.height = `${h}px`
  }
}

function animTick(now) {
  const dt = lastRafTime > 0 ? (now - lastRafTime) / 1000 : 1 / 60
  lastRafTime = now

  engine.updateInputs(state.progress, state.status, state.installMode)
  engine.step(dt)

  const done = engine.isCompleted()
  if (done && !state.finaleReached) {
    state.finaleReached = true
    if (state.status === 'completed' && state.step === 'installing') {
      if (state.silent) {
        clearTimeout(silentFinishTimer)
        silentFinishTimer = setTimeout(() => {
          postToHost({ cmd: 'finish', launch: state.launchAfterFinish })
        }, 450)
      } else {
        setTimeout(() => {
          if (state.step === 'installing' && state.status === 'completed') {
            state.step = 'finished'
            renderUI()
          }
        }, 350)
      }
    }
  } else if (!done) {
    state.finaleReached = false
  }

  const canvas = $('anim-canvas')
  if (canvas && (state.step === 'installing' || state.step === 'finished')) {
    syncCanvasSize()
    const ctx = canvas.getContext('2d')
    if (ctx) {
      const dpr = Math.min(window.devicePixelRatio || 1, 2)
      ctx.save()
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      engine.render(ctx, canvas.width / dpr, canvas.height / dpr, isDarkMode())
      ctx.restore()
    }
  }

  window.requestAnimationFrame(animTick)
}

function ensureAnimationRunning() {
  if (animStarted) return
  animStarted = true
  loadAnimationAssets('./assets')
    .then(assets => {
      engine.setAssets(assets)
      engine.setInstallMode(state.installMode)
      syncCanvasSize()
      lastRafTime = performance.now()
      window.requestAnimationFrame(animTick)
    })
    .catch(() => {
      // Keep installer functional even if WebP decoding fails
    })
}

function renderStepper() {
  const list = $('wizard-steps')
  if (state.uninstallMode) {
    list.classList.add('hidden')
    return
  }
  list.classList.remove('hidden')
  const order = ['welcome', 'options', 'installing', 'finished']
  const curIdx = Math.max(0, order.indexOf(state.step))
  for (const li of list.querySelectorAll('.wizard-step-item')) {
    const idx = order.indexOf(li.dataset.step)
    li.classList.toggle('active', idx === curIdx)
    li.classList.toggle('done', idx < curIdx)
    const dot = li.querySelector('.step-dot')
    dot.textContent = idx < curIdx ? '✓' : String(idx + 1)
  }
}

function makeButton(label, cls, onClick, disabled = false) {
  const btn = document.createElement('button')
  btn.type = 'button'
  btn.className = `btn ${cls}`.trim()
  btn.textContent = label
  btn.disabled = disabled
  btn.addEventListener('click', onClick)
  return btn
}

function renderFooter() {
  const dict = t()
  const box = $('footer-actions')
  box.innerHTML = ''

  if (state.step === 'welcome') {
    box.appendChild(makeButton(dict.btnCancel, '', () => postToHost({ cmd: 'close' })))
    box.appendChild(
      makeButton(
        dict.btnNext,
        'btn-primary',
        () => {
          state.step = 'options'
          renderUI()
        },
        !$('chk-license').checked
      )
    )
    return
  }

  if (state.step === 'options') {
    box.appendChild(
      makeButton(dict.btnPrev, '', () => {
        state.step = 'welcome'
        renderUI()
      })
    )
    box.appendChild(
      makeButton(
        dict.btnInstall,
        'btn-primary',
        startInstall,
        !state.installDir.trim()
      )
    )
    return
  }

  if (state.step === 'installing') {
    if (state.error || state.cancelled) {
      box.appendChild(makeButton(dict.btnClose, '', () => postToHost({ cmd: 'close' })))
      if (!state.silent) {
        box.appendChild(
          makeButton(dict.btnBackOptions, 'btn-primary', () => {
            state.step = 'options'
            state.error = ''
            state.cancelled = false
            state.status = 'idle'
            renderUI()
          })
        )
      } else {
        box.appendChild(makeButton(dict.btnRetry, 'btn-primary', startInstall))
      }
      return
    }
    if (!state.noCancel) {
      box.appendChild(
        makeButton(
          dict.btnCancelInstall,
          '',
          () => {
            if (!state.busy || state.cancelling) return
            state.cancelling = true
            state.status = 'cancelling'
            state.stageTitle = dict.cancelling
            renderUI()
            postToHost({ cmd: 'cancel' })
          },
          state.cancelling || !state.busy
        )
      )
    }
    return
  }

  if (state.step === 'finished') {
    box.appendChild(
      makeButton(dict.btnFinish, 'btn-primary', () => {
        postToHost({ cmd: 'finish', launch: state.launchAfterFinish })
      })
    )
    return
  }

  if (state.step === 'uninstall') {
    if (state.uninstallDone) {
      box.appendChild(makeButton(dict.btnClose, 'btn-primary', () => postToHost({ cmd: 'close' })))
      return
    }
    box.appendChild(
      makeButton(dict.btnCancel, '', () => postToHost({ cmd: 'close' }), state.uninstallBusy)
    )
    box.appendChild(
      makeButton(
        dict.btnUninstall,
        'btn-danger',
        () => {
          state.uninstallBusy = true
          state.uninstallError = ''
          renderUI()
          postToHost({
            cmd: 'startUninstall',
            installDir: state.installDir,
            removeUserData: $('chk-remove-userdata').checked,
          })
        },
        state.uninstallBusy
      )
    )
  }
}

function renderUI() {
  const dict = t()
  document.documentElement.lang = state.lang === 'en' ? 'en' : 'zh-CN'
  document.title = state.uninstallMode
    ? dict.titleUninstall
    : state.silent
      ? dict.titleUpdate
      : dict.titleInstall

  $('wizard-title').textContent = state.uninstallMode
    ? dict.titleUninstall
    : state.silent
      ? dict.titleUpdate
      : dict.titleInstall
  $('version-tag').textContent = state.version
  $('silent-tag').classList.toggle('hidden', !state.silent)
  $('incremental-tag').textContent = dict.tagIncremental
  $('incremental-tag').classList.toggle('hidden', state.installMode !== 'incremental')

  $('wizard-subtitle').textContent = state.uninstallMode
    ? dict.subtitleUninstall
    : state.installMode === 'incremental'
      ? dict.subtitleIncremental
      : state.existingInstallDetected
        ? dict.subtitleUpgrade
        : dict.subtitleFresh

  $('step-label-welcome').textContent = dict.stepWelcome
  $('step-label-options').textContent = dict.stepOptions
  $('step-label-installing').textContent = dict.stepInstalling
  $('step-label-finished').textContent = dict.stepFinished

  $('welcome-heading').textContent = dict.welcomeHeading(state.version)
  $('welcome-desc').textContent = dict.welcomeDesc
  $('license-text').textContent = state.licenseText || DEFAULT_LICENSE_SUMMARY
  $('lbl-license').textContent = dict.licenseAgree

  $('options-heading').textContent = dict.optionsHeading
  $('options-desc').textContent = dict.optionsDesc
  const upgradeBanner = $('upgrade-banner')
  if (state.existingInstallDetected) {
    upgradeBanner.textContent = dict.upgradeBanner(state.installDir)
    upgradeBanner.classList.remove('hidden')
  } else {
    upgradeBanner.classList.add('hidden')
  }

  $('lbl-install-dir').textContent = dict.lblInstallDir
  $('btn-browse').textContent = dict.browse
  if ($('input-install-dir').value !== state.installDir) {
    $('input-install-dir').value = state.installDir
  }
  $('space-hint').textContent =
    state.payloadBytes > 0 ? dict.spaceHint(state.payloadBytes, state.fileCount) : ''
  $('lbl-tasks').textContent = dict.lblTasks
  $('lbl-desktop').textContent = dict.desktopIcon
  $('lbl-startmenu').textContent = dict.startMenu
  $('lbl-force-close').textContent = dict.forceClose
  $('lbl-launch').textContent = dict.launchAfter

  $('chk-desktop').checked = state.createDesktopIcon
  $('chk-startmenu').checked = state.createStartMenu
  $('chk-force-close').checked = state.forceCloseRunning
  $('chk-launch').checked = state.launchAfterFinish
  $('chk-finish-launch').checked = state.launchAfterFinish
  $('lbl-finish-launch').textContent = dict.finishLaunch

  $('pane-welcome').classList.toggle('hidden', state.step !== 'welcome')
  $('pane-options').classList.toggle('hidden', state.step !== 'options')
  $('pane-stage').classList.toggle(
    'hidden',
    state.step !== 'installing' && state.step !== 'finished'
  )
  $('pane-uninstall').classList.toggle('hidden', state.step !== 'uninstall')

  $('slot-installing').classList.toggle('hidden', state.step !== 'installing')
  $('slot-finished').classList.toggle('hidden', state.step !== 'finished')

  if (state.step === 'installing') {
    ensureAnimationRunning()
    $('install-stage-title').textContent = state.stageTitle || dict.preparing
    $('install-percent').textContent = `${state.progress.toFixed(1)}%`
    $('progress-fill').style.width = `${Math.max(0, Math.min(100, state.progress))}%`
    $('install-file-line').textContent = state.currentFile
      ? dict.writingPrefix(state.currentFile)
      : ''
    $('install-bytes-line').textContent =
      state.totalBytes > 0
        ? `${formatBytes(state.bytesWritten)} / ${formatBytes(state.totalBytes)}${
            state.speedBytesPerSec > 0 ? ` · ${formatBytes(state.speedBytesPerSec)}/s` : ''
          }`
        : ''
    const errEl = $('install-error-banner')
    const errMsg = state.error || (state.cancelled ? dict.cancelled : '')
    errEl.textContent = errMsg
    errEl.classList.toggle('hidden', !errMsg)
  }

  if (state.step === 'finished') {
    ensureAnimationRunning()
    $('finish-title').textContent = dict.finishTitle(state.version)
    $('finish-path').textContent = dict.finishPath(state.installDir)
  }

  if (state.step === 'uninstall') {
    $('uninstall-heading').textContent = dict.uninstallHeading
    $('uninstall-desc').textContent = dict.uninstallDesc
    $('lbl-uninstall-dir').textContent = dict.lblUninstallDir
    $('input-uninstall-dir').value = state.installDir
    $('lbl-remove-userdata').textContent = dict.removeUserdata
    const st = $('uninstall-status')
    if (state.uninstallBusy) {
      st.textContent = dict.uninstalling
      st.classList.remove('hidden')
    } else if (state.uninstallDone) {
      st.textContent = dict.uninstallDone
      st.classList.remove('hidden')
    } else {
      st.classList.add('hidden')
    }
    const ue = $('uninstall-error')
    ue.textContent = state.uninstallError
    ue.classList.toggle('hidden', !state.uninstallError)
  }

  renderStepper()
  renderFooter()
}

function startInstall() {
  const dict = t()
  state.step = 'installing'
  state.progress = 0
  state.status = 'downloading'
  state.stageTitle = dict.preparing
  state.currentFile = ''
  state.bytesWritten = 0
  state.speedBytesPerSec = 0
  state.error = ''
  state.cancelled = false
  state.busy = true
  state.cancelling = false
  state.finaleReached = false
  engine.setInstallMode(state.installMode)
  engine.reset()
  renderUI()

  const sent = postToHost({
    cmd: 'startInstall',
    installDir: state.installDir.trim(),
    createDesktopIcon: state.createDesktopIcon,
    createStartMenu: state.createStartMenu,
    launchAfterFinish: state.launchAfterFinish,
    forceCloseRunning: state.forceCloseRunning,
    installMode: state.installMode,
  })

  if (!sent) {
    // Standalone browser preview simulation when opened outside WebView2 host
    runBrowserPreviewSimulation()
  }
}

function runBrowserPreviewSimulation() {
  const fast = state.installMode === 'incremental'
  const durationMs = fast ? 2400 : 12000
  const started = performance.now()
  const totalBytes = fast ? 18 * 1024 * 1024 : 560 * 1024 * 1024
  const timer = setInterval(() => {
    if (state.cancelling) {
      clearInterval(timer)
      state.busy = false
      state.cancelling = false
      state.cancelled = true
      state.status = 'cancelling'
      renderUI()
      return
    }
    const ratio = Math.min(1, (performance.now() - started) / durationMs)
    state.progress = Number((ratio * 100).toFixed(1))
    state.totalBytes = totalBytes
    state.bytesWritten = Math.round(totalBytes * ratio)
    state.speedBytesPerSec = Math.round(totalBytes / (durationMs / 1000))
    state.stageTitle = fast ? '正在应用增量更新…' : '正在写入程序文件…'
    state.currentFile = ratio < 0.8 ? 'resources\\app.asar' : 'AUTO-MAS.exe'
    if (ratio >= 1) {
      clearInterval(timer)
      state.busy = false
      state.status = 'completed'
    }
    renderUI()
  }, 80)
}

// Host -> WebView event receiver
window.__masInstallerReceive = function handleHostMessage(msg) {
  if (!msg || typeof msg !== 'object') return
  if (msg.type === 'init') {
    state.lang = msg.lang === 'en' ? 'en' : 'zh'
    state.version = msg.version || 'v0.0.0'
    state.licenseText = msg.licenseText || DEFAULT_LICENSE_SUMMARY
    state.installDir = msg.installDir || state.installDir
    state.existingInstallDetected = Boolean(msg.existingInstallDetected)
    state.payloadBytes = Number(msg.payloadBytes || 0)
    state.fileCount = Number(msg.fileCount || 0)
    state.silent = Boolean(msg.silent)
    state.noCancel = Boolean(msg.noCancel)
    state.uninstallMode = Boolean(msg.uninstallMode)
    state.installMode = msg.installMode === 'incremental' ? 'incremental' : 'full'
    state.createDesktopIcon = Boolean(msg.createDesktopIcon)
    state.createStartMenu = msg.createStartMenu !== false
    state.forceCloseRunning = msg.forceCloseRunning !== false
    state.launchAfterFinish = msg.launchAfterFinish !== false
    engine.setInstallMode(state.installMode)

    if (state.uninstallMode) {
      state.step = 'uninstall'
      renderUI()
    } else if (state.silent || msg.resumeInstall) {
      startInstall()
    } else {
      state.step = 'welcome'
      renderUI()
    }
    return
  }

  if (msg.type === 'dirSelected') {
    if (typeof msg.path === 'string' && msg.path.trim()) {
      state.installDir = msg.path.trim()
      state.existingInstallDetected = Boolean(msg.existingInstallDetected)
      renderUI()
    }
    return
  }

  if (msg.type === 'dirProbed') {
    state.existingInstallDetected = Boolean(msg.existingInstallDetected)
    renderUI()
    return
  }

  if (msg.type === 'progress') {
    state.progress = Number(msg.percent ?? state.progress)
    state.stageTitle = msg.stageTitle || state.stageTitle
    state.currentFile = msg.currentFile || ''
    state.bytesWritten = Number(msg.bytesWritten ?? state.bytesWritten)
    state.totalBytes = Number(msg.totalBytes ?? state.totalBytes)
    state.speedBytesPerSec = Number(msg.speedBytesPerSec ?? state.speedBytesPerSec)
    if (msg.installMode === 'full' || msg.installMode === 'incremental') {
      state.installMode = msg.installMode
    }
    renderUI()
    return
  }

  if (msg.type === 'completed') {
    state.busy = false
    state.cancelling = false
    state.progress = 100
    state.status = 'completed'
    if (typeof msg.installDir === 'string' && msg.installDir) {
      state.installDir = msg.installDir
    }
    renderUI()
    // Fallback safety timer in case animation assets failed to decode
    if (!state.finaleReached) {
      clearTimeout(silentFinishTimer)
      silentFinishTimer = setTimeout(() => {
        if (state.step === 'installing' && state.status === 'completed') {
          if (state.silent) {
            postToHost({ cmd: 'finish', launch: state.launchAfterFinish })
          } else {
            state.step = 'finished'
            renderUI()
          }
        }
      }, 10_000)
    }
    return
  }

  if (msg.type === 'cancelled') {
    state.busy = false
    state.cancelling = false
    state.cancelled = true
    state.status = 'cancelling'
    renderUI()
    return
  }

  if (msg.type === 'failed') {
    state.busy = false
    state.cancelling = false
    state.error = msg.error || 'Unknown installation error'
    state.status = 'failed'
    renderUI()
    return
  }

  if (msg.type === 'uninstallResult') {
    state.uninstallBusy = false
    if (msg.success) {
      state.uninstallDone = true
      state.uninstallError = ''
    } else {
      state.uninstallError = msg.error || 'Uninstall failed'
    }
    renderUI()
  }
}

// Wire DOM events
$('chk-license').addEventListener('change', () => renderFooter())
$('input-install-dir').addEventListener('input', e => {
  state.installDir = e.target.value
  renderFooter()
  postToHost({ cmd: 'probeDir', installDir: state.installDir })
})
$('btn-browse').addEventListener('click', () => {
  postToHost({ cmd: 'pickDir', currentDir: state.installDir })
})
$('chk-desktop').addEventListener('change', e => {
  state.createDesktopIcon = e.target.checked
})
$('chk-startmenu').addEventListener('change', e => {
  state.createStartMenu = e.target.checked
})
$('chk-force-close').addEventListener('change', e => {
  state.forceCloseRunning = e.target.checked
})
$('chk-launch').addEventListener('change', e => {
  state.launchAfterFinish = e.target.checked
})
$('chk-finish-launch').addEventListener('change', e => {
  state.launchAfterFinish = e.target.checked
})

// Notify Rust host that UI is ready, or run preview mode in a standalone browser
if (!postToHost({ cmd: 'ready' })) {
  const params = new URLSearchParams(window.location.search)
  const preview = params.get('preview')
  if (params.get('dark') === '1') {
    document.documentElement.classList.add('dark')
  }
  window.__masInstallerReceive({
    type: 'init',
    lang: params.get('lang') === 'en' ? 'en' : 'zh',
    version: 'v5.10.0-beta.1',
    installDir: 'C:\\Program Files\\AUTO-MAS',
    existingInstallDetected: preview === 'upgrade' || preview === 'incremental',
    payloadBytes: preview === 'incremental' ? 18 * 1024 * 1024 : 564 * 1024 * 1024,
    fileCount: preview === 'incremental' ? 42 : 6373,
    silent: preview === 'silent' || preview === 'incremental',
    noCancel: preview === 'silent',
    uninstallMode: preview === 'uninstall',
    installMode: preview === 'incremental' ? 'incremental' : 'full',
  })
}
