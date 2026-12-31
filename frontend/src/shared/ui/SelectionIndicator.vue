<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'
import {
  composeSelectionTraversalPoses,
  getRemainingSelectionTraversalPath,
  isInterfaceMotionActive,
  playSelectionIndicator,
  playSelectionTraversal,
  type SelectionIndicatorPose,
} from '@/shared/utils/interfaceMotion'

interface Props {
  containerRef: HTMLElement | null | Ref<HTMLElement | null>
  activeKey: string
  variant?: 'nav' | 'segmented'
  layoutKey?: string
  traverseOrdered?: boolean
  motionEnabled?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  variant: 'nav',
  layoutKey: '',
  traverseOrdered: false,
  motionEnabled: true,
})

interface SelectionStop {
  key: string
  pose: SelectionIndicatorPose
}

const indicatorRef = ref<HTMLDivElement | null>(null)

let disposed = false
let currentAnimation: Animation | null = null
let observedElement: Element | null = null
let lastSignature: string | null = null
let lastTargetKey = props.activeKey
let pendingFrame: number | null = null
let pendingGeometryRefresh = false
let resizeObserver: ResizeObserver | null = null
let boundContainer: HTMLElement | null = null
let reducedMotionQuery: MediaQueryList | null = null

const resolveContainer = (): HTMLElement | null => {
  const source = props.containerRef
  if (!source) return null
  if ('value' in source) return source.value
  return source
}

const measure = (element: Element, container: HTMLElement, containerRect: DOMRect) => {
  const rect = element.getBoundingClientRect()
  return {
    x: rect.left - containerRect.left + container.scrollLeft,
    y: rect.top - containerRect.top + container.scrollTop,
    width: rect.width,
    height: rect.height,
  }
}

const applyPose = (indicator: HTMLElement, pose: SelectionIndicatorPose) => {
  indicator.style.width = `${pose.width}px`
  indicator.style.height = `${pose.height}px`
  indicator.style.transform = `translate3d(${pose.x}px, ${pose.y}px, 0)`
  indicator.style.opacity = '1'
}

const hide = (indicator: HTMLElement) => {
  currentAnimation?.cancel()
  currentAnimation = null
  pendingGeometryRefresh = false
  indicator.style.opacity = '0'
  lastSignature = null
}

const canAnimate = (indicator: HTMLElement) =>
  props.motionEnabled &&
  typeof window !== 'undefined' &&
  typeof indicator.animate === 'function' &&
  isInterfaceMotionActive()

const update = () => {
  if (disposed) return
  const container = resolveContainer()
  const indicator = indicatorRef.value
  if (!container || !indicator) return

  const targetKey = props.activeKey
  const active = Array.from(container.querySelectorAll<HTMLElement>('[data-selection-key]')).find(
    el => el.getAttribute('data-selection-key') === targetKey
  )

  if (!active) {
    hide(indicator)
    lastTargetKey = targetKey
    return
  }

  const containerRect = container.getBoundingClientRect()
  const style = getComputedStyle(container)
  const adjustedRect = new DOMRect(
    containerRect.left + parseFloat(style.borderLeftWidth || '0'),
    containerRect.top + parseFloat(style.borderTopWidth || '0'),
    containerRect.width,
    containerRect.height
  )
  const next = measure(active, container, adjustedRect)
  if (next.width <= 0 || next.height <= 0) {
    hide(indicator)
    lastTargetKey = targetKey
    return
  }

  const signature = [next.x, next.y, next.width, next.height].map(v => v.toFixed(2)).join('|')
  const selectionChanged = lastTargetKey !== targetKey
  const motionAllowed = canAnimate(indicator)
  const animationWasRunning = currentAnimation !== null && currentAnimation.playState === 'running'

  if (!motionAllowed) {
    currentAnimation?.cancel()
    currentAnimation = null
    pendingGeometryRefresh = false
  }

  if (!selectionChanged && signature === lastSignature && !pendingGeometryRefresh) return

  if (animationWasRunning && !selectionChanged && motionAllowed) {
    pendingGeometryRefresh = true
    return
  }

  const continueLayoutMotion = pendingGeometryRefresh
  pendingGeometryRefresh = false
  const shouldAnimate =
    motionAllowed && (selectionChanged || animationWasRunning || continueLayoutMotion)

  const currentPose =
    shouldAnimate && indicator.style.opacity !== '0'
      ? (() => {
          const pose = measure(indicator, container, adjustedRect)
          return pose.width > 0 && pose.height > 0 ? pose : null
        })()
      : null

  const stops: SelectionStop[] | null =
    currentPose && props.traverseOrdered
      ? Array.from(container.querySelectorAll<HTMLElement>('[data-selection-key]')).flatMap(el => {
          const key = el.getAttribute('data-selection-key')
          if (!key) return []
          const pose = measure(el, container, adjustedRect)
          return pose.width > 0 && pose.height > 0 ? [{ key, pose }] : []
        })
      : null

  currentAnimation?.cancel()
  currentAnimation = null
  applyPose(indicator, next)
  lastSignature = signature
  lastTargetKey = targetKey

  if (resizeObserver && observedElement !== active) {
    if (observedElement) resizeObserver.unobserve(observedElement)
    resizeObserver.observe(active)
    observedElement = active
  }

  if (!currentPose) return

  if (stops) {
    const path = getRemainingSelectionTraversalPath(stops, currentPose, targetKey)
    const poses = composeSelectionTraversalPoses(
      currentPose,
      path.length > 0 ? path.map(stop => stop.pose) : [next]
    )
    currentAnimation = playSelectionTraversal(indicator, poses, true)
  } else {
    currentAnimation = playSelectionIndicator(
      indicator,
      currentPose,
      next,
      true,
      props.variant === 'segmented'
    )
  }

  if (currentAnimation) {
    const animation = currentAnimation
    animation.onfinish = () => {
      if (!disposed && currentAnimation === animation) scheduleUpdate()
    }
  }
}

const scheduleUpdate = () => {
  if (disposed || pendingFrame !== null) return
  pendingFrame = requestAnimationFrame(() => {
    pendingFrame = null
    update()
  })
}

const bindObservers = () => {
  unbindObservers()
  const container = resolveContainer()
  if (!container) return
  boundContainer = container
  resizeObserver = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(scheduleUpdate)
  resizeObserver?.observe(container)
  resizeObserver?.observe(document.documentElement)
  container.addEventListener('scroll', scheduleUpdate, { capture: true, passive: true })
  window.addEventListener('resize', scheduleUpdate)
  reducedMotionQuery =
    typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null
  reducedMotionQuery?.addEventListener?.('change', scheduleUpdate)
  scheduleUpdate()
}

const unbindObservers = () => {
  if (pendingFrame !== null) {
    cancelAnimationFrame(pendingFrame)
    pendingFrame = null
  }
  currentAnimation?.cancel()
  currentAnimation = null
  resizeObserver?.disconnect()
  resizeObserver = null
  observedElement = null
  if (boundContainer) {
    boundContainer.removeEventListener('scroll', scheduleUpdate, { capture: true })
    boundContainer = null
  }
  window.removeEventListener('resize', scheduleUpdate)
  reducedMotionQuery?.removeEventListener?.('change', scheduleUpdate)
  reducedMotionQuery = null
}

onMounted(() => {
  bindObservers()
})

watch(
  () => resolveContainer(),
  () => {
    bindObservers()
  }
)

watch(
  () => [props.activeKey, props.layoutKey, props.motionEnabled],
  () => {
    scheduleUpdate()
  }
)

onBeforeUnmount(() => {
  disposed = true
  unbindObservers()
})
</script>

<template>
  <div
    ref="indicatorRef"
    aria-hidden="true"
    :data-selection-indicator="variant"
    :data-active-selection="activeKey"
    class="app-selection-indicator"
    :class="`app-selection-indicator-${variant}`"
    style="opacity: 0"
  />
</template>

<style scoped>
.app-selection-indicator {
  position: absolute;
  top: 0;
  left: 0;
  z-index: 0;
  pointer-events: none;
  transform-origin: top left;
  will-change: transform, width, height;
}

.app-selection-indicator-nav {
  border-radius: 8px;
  background: var(--app-primary-soft);
  border: 1px solid var(--app-primary-border);
}

.app-selection-indicator-segmented {
  border-radius: 6px;
  background: var(--app-surface-panel);
  border: 1px solid var(--app-border);
  box-shadow: var(--app-shadow-ctrl);
}
</style>
