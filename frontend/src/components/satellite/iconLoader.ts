const FIRST_FRAME_MS = 5000
const LATE_LIMIT_MS = 15000
const RETRY_DELAYS = [1000, 3000]

interface LoadOptions {
  signal: AbortSignal
  enableRecovery?: boolean
  logger?: Record<'warn' | 'info', (message: string) => unknown>
}

interface IconSource {
  key: string
  iconUrl: string
  fallbackIconUrl?: string
}

interface IconSlot {
  canvas: HTMLCanvasElement
  isFallback: boolean
  onRecovered?: (canvas: HTMLCanvasElement) => void
}

function resourceName(url: string) {
  if (/^data:/i.test(url)) return 'data-uri'
  const path = url.replace(/^(?:https?:)?\/\/[^/?#]*/i, '')
  return path.split(/[?#]/, 1)[0].split(/[/\\]/).pop() || 'icon'
}

function placeholder() {
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 64
  const ctx = canvas.getContext('2d')!
  ctx.fillStyle = '#888888'
  ctx.fillRect(0, 0, 64, 64)
  return canvas
}

function draw(img: HTMLImageElement, maxSide: number) {
  const { naturalWidth: w, naturalHeight: h } = img
  const scale = Math.min(1, maxSide / Math.max(w, h))
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(w * scale))
  canvas.height = Math.max(1, Math.round(h * scale))
  const ctx = canvas.getContext('2d')!
  if (scale < 1) ctx.imageSmoothingQuality = 'high'
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height)
  return canvas
}

function delay(ms: number, signal: AbortSignal) {
  return new Promise<void>(resolve => {
    const timer = setTimeout(finish, ms)
    function finish() {
      clearTimeout(timer)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    signal.addEventListener('abort', finish, { once: true })
  })
}

function requestImage(
  url: string,
  maxSide: number,
  signal: AbortSignal,
  log: (level: 'info' | 'warn', event: string, reason?: string) => void,
  firstFrame?: { remaining: number; showPlaceholder: () => void; enableRecovery: boolean }
): Promise<HTMLCanvasElement | null> {
  return new Promise(done => {
    const img = new Image()
    let late = false
    const soft = firstFrame
      ? setTimeout(
          () => {
            late = true
            log('warn', 'timeout', firstFrame.enableRecovery ? 'waiting-for-late-load' : 'still')
            firstFrame.showPlaceholder()
            if (!firstFrame.enableRecovery) finish(null)
          },
          Math.max(0, firstFrame.remaining)
        )
      : undefined
    const hard = setTimeout(
      () => {
        if (firstFrame) log('warn', 'hard-timeout')
        else log('warn', 'timeout', 'retry-timeout')
        finish(null)
      },
      firstFrame ? LATE_LIMIT_MS : FIRST_FRAME_MS
    )
    function finish(canvas: HTMLCanvasElement | null) {
      clearTimeout(soft)
      clearTimeout(hard)
      img.onload = img.onerror = null
      signal.removeEventListener('abort', abort)
      done(canvas)
    }
    function abort() {
      finish(null)
    }
    function fail(reason: string) {
      log('warn', 'error', reason)
      finish(null)
    }
    signal.addEventListener('abort', abort, { once: true })
    img.onload = () => {
      if (!(img.naturalWidth > 0 && img.naturalHeight > 0)) return fail('zero-size')
      try {
        const canvas = draw(img, maxSide)
        if (late) log('info', 'late-load')
        else if (!firstFrame) log('info', 'recovered')
        finish(canvas)
      } catch {
        fail('draw-error')
      }
    }
    img.onerror = () => fail('load-error')
    // 后端图标必须按 CORS 加载，避免污染 WebGL 贴图。
    try {
      if (/^https?:/i.test(url) && new URL(url).origin !== window.location.origin) {
        img.crossOrigin = 'anonymous'
      }
      img.src = url
    } catch {
      fail('invalid-url')
    }
  })
}

/** 每槽串行尝试主图和备图。首屏只等一次预算，超时不丢掉还在加载的图片。 */
function loadSlot(
  { key, iconUrl, fallbackIconUrl }: IconSource,
  maxSide: number,
  { signal, enableRecovery = true, logger }: LoadOptions
): Promise<IconSlot | null> {
  const sources = [iconUrl]
  if (fallbackIconUrl && fallbackIconUrl !== iconUrl) sources.push(fallbackIconUrl)
  const start = performance.now()
  let slot: IconSlot | undefined
  let attempt = 1
  let url = iconUrl

  function log(level: 'info' | 'warn', event: string, reason = event) {
    try {
      const target = logger ?? globalThis.window?.electronAPI?.getLogger?.('卫星动画')
      const source = url === iconUrl ? 'primary' : 'fallback'
      const elapsedMs = Math.round(performance.now() - start)
      const message = `图标 ${event} key=${key} source=${source} resource=${resourceName(url)} attempt=${attempt} elapsedMs=${elapsedMs} reason=${reason}`
      void Promise.resolve(target?.[level](message)).catch(() => {})
    } catch {
      // 日志桥未就绪时仍要完成加载。
    }
  }

  return new Promise((resolve, reject) => {
    function showPlaceholder() {
      slot = { canvas: placeholder(), isFallback: true }
      resolve(slot)
    }

    async function run() {
      for (; attempt <= RETRY_DELAYS.length + 1; attempt++) {
        if (attempt > 1) {
          await delay(RETRY_DELAYS[attempt - 2], signal)
          if (signal.aborted) return
          url = iconUrl
          log('info', 'retry')
        }
        for (url of sources) {
          const canvas = await requestImage(
            url,
            maxSide,
            signal,
            log,
            slot
              ? undefined
              : {
                  remaining: FIRST_FRAME_MS - (performance.now() - start),
                  showPlaceholder,
                  enableRecovery,
                }
          )
          if (signal.aborted) return
          if (canvas) {
            if (!slot) resolve({ canvas, isFallback: false })
            else {
              slot.canvas = canvas
              slot.isFallback = false
              slot.onRecovered?.(canvas)
            }
            return
          }
          if (slot && !enableRecovery) return
        }
        if (!slot) showPlaceholder()
        if (!enableRecovery) return
        if (attempt === RETRY_DELAYS.length + 1) log('warn', 'exhausted')
      }
    }
    if (signal.aborted) return resolve(null)
    void run().then(
      () => resolve(null),
      error => {
        // 首帧交付后 Promise 已兑现，贴图替换异常仍需可见。
        if (slot) log('warn', 'error', 'recovery-error')
        else reject(error)
      }
    )
  })
}

/** 保留槽位引用，其他图片仍在加载时完成的恢复也会出现在首帧。中心图保留原尺寸供彩蛋使用。 */
export async function loadSceneImages(
  center: string,
  modules: readonly IconSource[],
  maxSide: number,
  options: LoadOptions
) {
  const slots: (IconSlot | null)[] = await Promise.all([
    loadSlot({ key: 'center', iconUrl: center }, Infinity, options),
    ...modules.map(module => loadSlot(module, maxSide, options)),
  ])
  if (!slots.every(slot => slot !== null) || options.signal.aborted) return null
  return slots
}
