export interface SelectionIndicatorPose {
  x: number
  y: number
  width: number
  height: number
}

const activeSelections = new WeakMap<HTMLElement, Animation>()
export const MAX_SELECTION_INDICATOR_DISTANCE = 240
const SELECTION_TRAVERSAL_BASE_DURATION = 240
const SELECTION_TRAVERSAL_HOP_DURATION = 18
const MAX_SELECTION_TRAVERSAL_DURATION = 420
const SELECTION_TRAVERSAL_EASING = 'cubic-bezier(0.22, 1, 0.36, 1)'

const roundMotionValue = (value: number) => Math.round(value * 1_000_000) / 1_000_000
const selectionTranslate = ({ x, y }: SelectionIndicatorPose) =>
  `translate3d(${roundMotionValue(x)}px, ${roundMotionValue(y)}px, 0)`

const selectionDistance = (previous: SelectionIndicatorPose, next: SelectionIndicatorPose) =>
  Math.hypot(
    next.x + next.width / 2 - (previous.x + previous.width / 2),
    next.y + next.height / 2 - (previous.y + previous.height / 2)
  )

const selectionCenter = (pose: SelectionIndicatorPose) => ({
  x: pose.x + pose.width / 2,
  y: pose.y + pose.height / 2,
})

export function isReducedMotionPreferred(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

export function isInterfaceMotionActive(): boolean {
  if (typeof document !== 'undefined' && document.documentElement?.dataset?.appMotion === 'off') {
    return false
  }
  return !isReducedMotionPreferred()
}

export type PageTransitionDirection = 'down' | 'up' | 'forward' | 'back'

const activePageEntries = new WeakMap<HTMLElement, Animation>()

/**
 * 方向换页入场动效（基于 Web Animations API，兼容单根与多根 Fragment 视图及 keep-alive）。
 * 快速连续切页时会立即取消上一帧动画并从新方向平滑切入，无空白停顿。
 */
export function playPageTransition(
  element: HTMLElement | null,
  direction: PageTransitionDirection,
  enabled: boolean
): Animation | null {
  if (!element) return null

  activePageEntries.get(element)?.cancel()
  activePageEntries.delete(element)

  if (!enabled || !isInterfaceMotionActive() || typeof element.animate !== 'function') {
    return null
  }

  let fromTransform = 'translate3d(0, 14px, 0) scale(0.992)'
  if (direction === 'up') fromTransform = 'translate3d(0, -14px, 0) scale(0.992)'
  else if (direction === 'forward') fromTransform = 'translate3d(18px, 0, 0) scale(0.994)'
  else if (direction === 'back') fromTransform = 'translate3d(-18px, 0, 0) scale(0.994)'

  const animation = element.animate(
    [
      { opacity: 0, transform: fromTransform },
      { opacity: 1, transform: 'translate3d(0, 0, 0) scale(1)' },
    ],
    {
      duration: 235,
      easing: SELECTION_TRAVERSAL_EASING,
    }
  )
  activePageEntries.set(element, animation)
  return animation
}

export function getSelectionTraversalPath<T extends { key: string }>(
  stops: readonly T[],
  previousKey: string,
  nextKey: string
): T[] {
  const previousIndex = stops.findIndex(stop => stop.key === previousKey)
  const nextIndex = stops.findIndex(stop => stop.key === nextKey)
  if (previousIndex < 0 || nextIndex < 0 || previousIndex === nextIndex) return []

  const step = nextIndex > previousIndex ? 1 : -1
  const path: T[] = []
  for (let index = previousIndex; ; index += step) {
    path.push(stops[index])
    if (index === nextIndex) break
  }
  return path
}

export function getNearestSelectionStop<T extends { key: string; pose: SelectionIndicatorPose }>(
  stops: readonly T[],
  pose: SelectionIndicatorPose
): T | null {
  let nearest: T | null = null
  let nearestDistance = Number.POSITIVE_INFINITY
  for (const stop of stops) {
    const distance = selectionDistance(pose, stop.pose)
    if (distance < nearestDistance) {
      nearest = stop
      nearestDistance = distance
    }
  }
  return nearest
}

/**
 * 返回滑块在飞行途中尚未经过的剩余项，支持连续快速点击无回弹打断。
 */
export function getRemainingSelectionTraversalPath<
  T extends { key: string; pose: SelectionIndicatorPose },
>(stops: readonly T[], currentPose: SelectionIndicatorPose, targetKey: string): T[] {
  const target = stops.find(stop => stop.key === targetKey)
  if (!target) return []

  const current = selectionCenter(currentPose)
  const targetCenter = selectionCenter(target.pose)
  const directionX = targetCenter.x - current.x
  const directionY = targetCenter.y - current.y
  if (Math.hypot(directionX, directionY) < 0.5) return [target]

  const anchor = getNearestSelectionStop(stops, currentPose)
  if (!anchor) return [target]

  const path = getSelectionTraversalPath(stops, anchor.key, targetKey)
  if (path.length === 0) return [target]

  const remaining = path.filter(stop => {
    const center = selectionCenter(stop.pose)
    const projection = (center.x - current.x) * directionX + (center.y - current.y) * directionY
    return projection >= 0
  })

  if (!remaining.some(stop => stop.key === targetKey)) remaining.push(target)
  return remaining
}

const isSameSelectionPose = (left: SelectionIndicatorPose, right: SelectionIndicatorPose) =>
  Math.abs(left.x - right.x) < 0.5 &&
  Math.abs(left.y - right.y) < 0.5 &&
  Math.abs(left.width - right.width) < 0.5 &&
  Math.abs(left.height - right.height) < 0.5

export function composeSelectionTraversalPoses(
  current: SelectionIndicatorPose | null,
  stops: readonly SelectionIndicatorPose[]
): SelectionIndicatorPose[] {
  const poses: SelectionIndicatorPose[] = []
  const append = (pose: SelectionIndicatorPose) => {
    const last = poses[poses.length - 1]
    if (!last || !isSameSelectionPose(last, pose)) poses.push(pose)
  }
  if (current) append(current)
  stops.forEach(append)
  return poses
}

const getSelectionTraversalDuration = (stopCount: number) =>
  Math.min(
    MAX_SELECTION_TRAVERSAL_DURATION,
    SELECTION_TRAVERSAL_BASE_DURATION + Math.max(0, stopCount - 2) * SELECTION_TRAVERSAL_HOP_DURATION
  )

/**
 * 按移动距离分配关键帧 offset，整段轨迹共用一条缓动曲线，不会在每个中间项停顿。
 */
export function getSelectionTraversalOffsets(stops: readonly SelectionIndicatorPose[]): number[] {
  if (stops.length <= 1) return stops.map(() => 0)

  const offsets = [0]
  for (let index = 1; index < stops.length; index += 1) {
    const previous = stops[index - 1]
    const next = stops[index]
    offsets.push(
      offsets[index - 1] +
        selectionDistance(previous, next) +
        Math.hypot(previous.width - next.width, previous.height - next.height)
    )
  }
  const total = offsets[offsets.length - 1]
  if (!(total > 0)) return stops.map((_, index) => index / (stops.length - 1))
  return offsets.map(offset => offset / total)
}

export function playSelectionTraversal(
  element: HTMLElement | null,
  stops: readonly SelectionIndicatorPose[],
  enabled: boolean
): Animation | null {
  if (!element) return null

  activeSelections.get(element)?.cancel()
  activeSelections.delete(element)

  if (
    stops.length < 2 ||
    !enabled ||
    !isInterfaceMotionActive() ||
    typeof element.animate !== 'function'
  ) {
    return null
  }

  const target = stops[stops.length - 1]
  if (!(target.width > 0 && target.height > 0)) return null

  const offsets = getSelectionTraversalOffsets(stops)
  const keyframes: Keyframe[] = stops.map((stop, index) => ({
    transform: `${selectionTranslate(stop)} scale(${roundMotionValue(stop.width / target.width)}, ${roundMotionValue(stop.height / target.height)})`,
    offset: offsets[index],
  }))

  const animation = element.animate(keyframes, {
    duration: getSelectionTraversalDuration(stops.length),
    easing: SELECTION_TRAVERSAL_EASING,
  })
  activeSelections.set(element, animation)
  return animation
}

export function playSelectionIndicator(
  element: HTMLElement | null,
  previous: SelectionIndicatorPose,
  next: SelectionIndicatorPose,
  enabled: boolean,
  spring = false
): Animation | null {
  if (!element) return null

  activeSelections.get(element)?.cancel()
  activeSelections.delete(element)

  if (selectionDistance(previous, next) > MAX_SELECTION_INDICATOR_DISTANCE) return null
  if (!(next.width > 0 && next.height > 0)) return null

  if (!enabled || !isInterfaceMotionActive() || typeof element.animate !== 'function') {
    return null
  }

  const scaleX = roundMotionValue(previous.width / next.width)
  const scaleY = roundMotionValue(previous.height / next.height)
  const animation = element.animate(
    [
      { transform: `${selectionTranslate(previous)} scale(${scaleX}, ${scaleY})` },
      { transform: `${selectionTranslate(next)} scale(1, 1)` },
    ],
    {
      duration: spring ? 290 : 220,
      easing: spring ? 'cubic-bezier(0.22, 1.32, 0.38, 1)' : SELECTION_TRAVERSAL_EASING,
    }
  )
  activeSelections.set(element, animation)
  return animation
}
