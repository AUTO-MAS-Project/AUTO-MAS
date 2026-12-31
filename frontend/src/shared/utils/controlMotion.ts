/**
 * 全局轻触感交互特效控制器：
 * 1. 按钮点击时在指针原点生成轻量圆形涟漪，并附带微弱弹性按压回弹；
 * 2. 记录触发弹窗的按钮原点，Ant Design Modal 弹出或显隐切换时平滑从微缩状态浮升入场；
 * 3. 仅观察 body 直接挂载的浮层容器与弹窗 wrap 显隐，不遍历应用主树；
 * 4. 当 `data-app-motion="off"` 或系统开启 `prefers-reduced-motion` 时断开监听与观察器，恢复时自动重新挂载。
 */

const ACTIONABLE_SELECTOR =
  'button, .ant-btn, [role="button"], [role="combobox"], [role="menuitem"], a[href]'

let lastActivation: HTMLElement | null = null
let lastActivationTimer: number | null = null

export function motionAllowed(): boolean {
  if (typeof document === 'undefined' || typeof window === 'undefined') return false
  if (document.documentElement?.dataset?.appMotion === 'off') return false
  if (
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  ) {
    return false
  }
  return typeof HTMLElement !== 'undefined' && typeof HTMLElement.prototype.animate === 'function'
}

export function getDialogOrigin(): HTMLElement | null {
  return lastActivation?.isConnected ? lastActivation : null
}

function clearActivationState(): void {
  if (lastActivationTimer !== null) {
    window.clearTimeout(lastActivationTimer)
    lastActivationTimer = null
  }
  lastActivation = null
}

function handleGlobalActivation(event: MouseEvent): void {
  const el =
    event.target instanceof Element ? event.target.closest<HTMLElement>(ACTIONABLE_SELECTOR) : null
  if (
    !(el instanceof HTMLElement) ||
    el.matches(':disabled, [aria-disabled="true"], .ant-btn-loading') ||
    !motionAllowed()
  ) {
    return
  }

  lastActivation = el
  if (lastActivationTimer !== null) window.clearTimeout(lastActivationTimer)
  lastActivationTimer = window.setTimeout(() => {
    if (lastActivation === el) lastActivation = null
    lastActivationTimer = null
  }, 400)

  if (
    !el.matches('button, .ant-btn') ||
    el.closest('[data-app-no-press], .title-bar, .ant-switch, .ant-checkbox, .ant-radio') ||
    el.matches(
      '[role="switch"], [role="checkbox"], [role="radio"], [data-selection-key], .ant-modal-close, .ant-drawer-close'
    )
  ) {
    return
  }

  const rect = el.getBoundingClientRect()
  if (!rect.width || !rect.height || rect.height > 96 || rect.width > 560) return

  const x = event.detail ? event.clientX - rect.left : rect.width / 2
  const y = event.detail ? event.clientY - rect.top : rect.height / 2
  const radius = Math.hypot(rect.width, rect.height)
  const style = getComputedStyle(el)

  const wave = document.createElement('span')
  wave.setAttribute('aria-hidden', 'true')
  Object.assign(wave.style, {
    position: 'fixed',
    pointerEvents: 'none',
    zIndex: '9999',
    left: `${rect.left}px`,
    top: `${rect.top}px`,
    width: `${rect.width}px`,
    height: `${rect.height}px`,
    borderRadius: style.borderRadius || '8px',
    background: style.color || 'currentColor',
  })
  document.body.append(wave)

  const at = ` at ${x}px ${y}px)`
  const ripple = wave.animate(
    [
      { clipPath: `circle(0px${at}`, opacity: 0.18 },
      { clipPath: `circle(${radius}px${at}`, opacity: 0 },
    ],
    { duration: 360, easing: 'ease-out', fill: 'forwards' }
  )

  const clear = () => {
    wave.remove()
    window.removeEventListener('scroll', clear, true)
  }
  window.addEventListener('scroll', clear, true)
  ripple.onfinish = ripple.oncancel = clear

  requestAnimationFrame(() => {
    if (!el.isConnected || !motionAllowed()) {
      clear()
      return
    }
    el.animate([{ scale: '0.96' }, { scale: '1.02' }, { scale: '1' }], {
      duration: 240,
      easing: 'cubic-bezier(0.22, 1, 0.36, 1)',
    })
  })
}

function animateModalElement(modalContent: HTMLElement): void {
  if (!motionAllowed() || modalContent.dataset.appModalAnimated === '1') return
  modalContent.dataset.appModalAnimated = '1'

  const origin = getDialogOrigin()
  let dx = 0
  let dy = 12
  if (origin && !modalContent.contains(origin)) {
    const oRect = origin.getBoundingClientRect()
    const mRect = modalContent.getBoundingClientRect()
    if (oRect.width > 0 && mRect.width > 0) {
      const rawDx = oRect.left + oRect.width / 2 - (mRect.left + mRect.width / 2)
      const rawDy = oRect.top + oRect.height / 2 - (mRect.top + mRect.height / 2)
      dx = Math.max(-36, Math.min(36, rawDx * 0.14))
      dy = Math.max(-28, Math.min(28, rawDy * 0.14))
    }
  }

  modalContent.animate(
    [
      { opacity: 0, transform: `translate3d(${dx}px, ${dy}px, 0) scale(0.955)` },
      { opacity: 1, transform: 'translate3d(0, 0, 0) scale(1)' },
    ],
    {
      duration: 230,
      easing: 'cubic-bezier(0.22, 1, 0.36, 1)',
    }
  )
}

function isModalWrapVisible(wrap: HTMLElement): boolean {
  if (wrap.style.display === 'none') return false
  return getComputedStyle(wrap).display !== 'none'
}

function isAppRootCandidate(element: HTMLElement): boolean {
  return element.id === 'app' || element.tagName === 'SCRIPT' || element.tagName === 'STYLE'
}

export function installControlMotion(): () => void {
  if (typeof document === 'undefined' || typeof window === 'undefined') return () => undefined

  const hasObserver = typeof MutationObserver !== 'undefined'
  let active = false
  let bodyObserver: MutationObserver | null = null
  const portalObservers = new Map<HTMLElement, MutationObserver>()
  const wrapObservers = new Map<HTMLElement, MutationObserver>()

  const syncModalWrap = (wrap: HTMLElement, allowAnimate: boolean) => {
    const content = wrap.querySelector<HTMLElement>('.ant-modal-content')
    if (!content) return
    if (!isModalWrapVisible(wrap)) {
      delete content.dataset.appModalAnimated
      return
    }
    if (allowAnimate && content.dataset.appModalAnimated !== '1') {
      requestAnimationFrame(() => animateModalElement(content))
    }
  }

  const untrackWrap = (wrap: HTMLElement) => {
    const observer = wrapObservers.get(wrap)
    if (!observer) return
    observer.disconnect()
    wrapObservers.delete(wrap)
  }

  const trackModalWrap = (wrap: HTMLElement, animateInitial: boolean) => {
    if (!hasObserver || wrapObservers.has(wrap)) return
    const observer = new MutationObserver(() => {
      syncModalWrap(wrap, true)
    })
    observer.observe(wrap, {
      attributes: true,
      attributeFilter: ['style'],
      childList: true,
    })
    wrapObservers.set(wrap, observer)
    syncModalWrap(wrap, animateInitial)
  }

  const scanPortalForWraps = (root: HTMLElement, animateInitial: boolean) => {
    if (root.classList.contains('ant-modal-wrap')) {
      trackModalWrap(root, animateInitial)
      return
    }
    for (const wrap of root.querySelectorAll<HTMLElement>('.ant-modal-wrap')) {
      trackModalWrap(wrap, animateInitial)
    }
  }

  const untrackPortal = (portal: HTMLElement) => {
    const observer = portalObservers.get(portal)
    if (observer) {
      observer.disconnect()
      portalObservers.delete(portal)
    }
    if (portal.classList.contains('ant-modal-wrap')) {
      untrackWrap(portal)
    } else {
      for (const wrap of portal.querySelectorAll<HTMLElement>('.ant-modal-wrap')) {
        untrackWrap(wrap)
      }
    }
  }

  const trackBodyChildPortal = (portal: HTMLElement, animateInitial: boolean) => {
    if (!hasObserver || isAppRootCandidate(portal)) return
    scanPortalForWraps(portal, animateInitial)

    if (portalObservers.has(portal)) return
    // Ant Design Vue 常先挂载空 div 到 body，再异步插入 .ant-modal-root / .ant-modal-wrap
    const observer = new MutationObserver(mutations => {
      for (const mutation of mutations) {
        for (const node of mutation.addedNodes) {
          if (node instanceof HTMLElement) {
            scanPortalForWraps(node, true)
          }
        }
        for (const node of mutation.removedNodes) {
          if (!(node instanceof HTMLElement)) continue
          if (node.classList.contains('ant-modal-wrap')) {
            untrackWrap(node)
          } else {
            for (const wrap of node.querySelectorAll<HTMLElement>('.ant-modal-wrap')) {
              untrackWrap(wrap)
            }
          }
        }
      }
    })
    observer.observe(portal, { childList: true, subtree: true })
    portalObservers.set(portal, observer)
  }

  const disconnectAllModalObservers = () => {
    bodyObserver?.disconnect()
    bodyObserver = null
    for (const observer of portalObservers.values()) observer.disconnect()
    portalObservers.clear()
    for (const observer of wrapObservers.values()) observer.disconnect()
    wrapObservers.clear()
  }

  const enable = () => {
    if (active || !motionAllowed()) return
    active = true
    document.addEventListener('click', handleGlobalActivation, true)

    if (hasObserver && document.body) {
      for (const child of Array.from(document.body.children)) {
        if (child instanceof HTMLElement) {
          trackBodyChildPortal(child, false)
        }
      }
      bodyObserver = new MutationObserver(mutations => {
        for (const mutation of mutations) {
          for (const node of mutation.addedNodes) {
            if (node instanceof HTMLElement) {
              trackBodyChildPortal(node, true)
            }
          }
          for (const node of mutation.removedNodes) {
            if (node instanceof HTMLElement) {
              untrackPortal(node)
            }
          }
        }
      })
      bodyObserver.observe(document.body, { childList: true })
    }
  }

  const disable = () => {
    if (!active) return
    active = false
    document.removeEventListener('click', handleGlobalActivation, true)
    disconnectAllModalObservers()
    clearActivationState()
  }

  const syncMotionState = () => {
    if (motionAllowed()) {
      enable()
    } else {
      disable()
    }
  }

  const rootPreferenceObserver = hasObserver
    ? new MutationObserver(syncMotionState)
    : null
  rootPreferenceObserver?.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-app-motion'],
  })

  const reducedMotionMedia =
    typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null
  reducedMotionMedia?.addEventListener?.('change', syncMotionState)

  syncMotionState()

  return () => {
    disable()
    rootPreferenceObserver?.disconnect()
    reducedMotionMedia?.removeEventListener?.('change', syncMotionState)
  }
}
