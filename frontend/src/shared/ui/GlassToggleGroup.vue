<script setup lang="ts" generic="T extends string | number">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

/**
 * 玻璃胶囊切换组，视觉与交互参考 @liquikit/react 的 ToggleGroup：
 * 全圆角浅灰胶囊轨道、带折射感的玻璃滑块、按压膨胀与移动时的流体挤压回弹，
 * 支持按住当前选中项左右拖拽切换。
 */
interface GlassToggleOption {
  value: T
  label?: string
  payload?: unknown
  disabled?: boolean
}

const props = withDefaults(
  defineProps<{
    value: T
    options: readonly GlassToggleOption[]
    ariaLabel?: string
    height?: number
    inset?: number
    minOptionWidth?: number
    pressScale?: number
    disabled?: boolean
  }>(),
  {
    ariaLabel: undefined,
    height: 42,
    inset: undefined,
    minOptionWidth: 136,
    pressScale: 1.38,
    disabled: false,
  }
)

const emit = defineEmits<{
  'update:value': [value: T]
  change: [value: T]
}>()

const rootRef = ref<HTMLDivElement | null>(null)
const rowRef = ref<HTMLDivElement | null>(null)
const optionEls: Array<HTMLElement | null> = []
const hitEls: Array<HTMLButtonElement | null> = []

const bounds = ref<Array<{ left: number; width: number }>>([])
const trackWidth = ref(0)

const inset = computed(() => props.inset ?? Math.round(props.height * 0.107))
const pillHeight = computed(() => props.height - inset.value * 2)
const activeIndex = computed(() => props.options.findIndex(option => option.value === props.value))
const measured = computed(
  () => trackWidth.value > 0 && bounds.value.length === props.options.length
)

/** 动画状态：数值全部用半隐式欧拉弹簧驱动，和 liquikit 使用同一组刚度/阻尼。 */
const motion = reactive({
  x: 0,
  xV: 0,
  span: 0,
  spanV: 0,
  stretch: 1,
  stretchV: 0,
  rest: 1,
  restV: 0,
  shadow: 0,
  shadowV: 0,
  squish: 0,
  squishV: 0,
})

const open = ref(false)
let initialised = false
let disposed = false
let rafId = 0
let lastTime = 0
let settleTimer: number | undefined

let pointerId: number | null = null
let pointerStartX = 0
let pointerStartCentre = Number.NaN
let pointerCanDrag = false
let pointerActive = false
let dragging = false
let suppressClick = false

const clamp = (value: number, low: number, high: number) =>
  value < low ? low : value > high ? high : value
const centreOf = (bound: { left: number; width: number }) => bound.left + bound.width / 2

function rubberBand(distance: number, limit: number) {
  if (distance <= 0 || limit <= 0) return 0
  return (1 - 1 / (distance / limit + 1)) * limit
}

function capsuleAt(centre: number) {
  const list = bounds.value
  const first = list[0]
  const last = list[list.length - 1]
  if (!first || !last) return { centre, width: 0 }
  if (centre <= centreOf(first)) return { centre, width: first.width }
  if (centre >= centreOf(last)) return { centre, width: last.width }
  for (let index = 0; index < list.length - 1; index += 1) {
    const from = list[index]
    const to = list[index + 1]
    if (centre > centreOf(to)) continue
    const t = (centre - centreOf(from)) / (centreOf(to) - centreOf(from) || 1)
    return { centre, width: from.width + (to.width - from.width) * t }
  }
  return { centre, width: last.width }
}

function nearestTo(centre: number) {
  let best = 0
  for (let index = 1; index < bounds.value.length; index += 1) {
    if (
      Math.abs(centreOf(bounds.value[index]) - centre) <
      Math.abs(centreOf(bounds.value[best]) - centre)
    ) {
      best = index
    }
  }
  return best
}

function setOptionEl(index: number, element: unknown) {
  optionEls[index] = (element as HTMLElement | null) ?? null
}

function setHitEl(index: number, element: unknown) {
  hitEls[index] = (element as HTMLButtonElement | null) ?? null
}

function measure() {
  const row = rowRef.value
  if (!row || !props.options.length) return
  const nextWidth = row.offsetWidth
  const nextBounds = props.options.map((_, index) => {
    const element = optionEls[index]
    return {
      left: element?.offsetLeft ?? 0,
      width: element?.offsetWidth ?? 0,
    }
  })
  const same =
    nextWidth === trackWidth.value &&
    nextBounds.length === bounds.value.length &&
    nextBounds.every(
      (bound, index) =>
        bound.left === bounds.value[index]?.left && bound.width === bounds.value[index]?.width
    )
  if (same) return
  trackWidth.value = nextWidth
  bounds.value = nextBounds
  syncInitialPosition()
}

function selectedBound() {
  return bounds.value[activeIndex.value]
}

function syncInitialPosition() {
  const bound = selectedBound()
  if (!bound) return
  if (!initialised) {
    motion.x = centreOf(bound)
    motion.xV = 0
    motion.span = bound.width
    motion.spanV = 0
    initialised = true
    return
  }
  kick()
}

function stepSpring(
  valueKey: 'x' | 'span' | 'stretch' | 'rest' | 'shadow' | 'squish',
  velocityKey: 'xV' | 'spanV' | 'stretchV' | 'restV' | 'shadowV' | 'squishV',
  target: number,
  dt: number,
  stiffness: number,
  damping: number,
  mass = 1
) {
  const steps = Math.max(1, Math.ceil(dt / 0.004))
  const h = dt / steps
  for (let index = 0; index < steps; index += 1) {
    const acceleration =
      (-stiffness * (motion[valueKey] - target) - damping * motion[velocityKey]) / mass
    motion[velocityKey] += acceleration * h
    motion[valueKey] += motion[velocityKey] * h
  }
}

function tick(now: number) {
  rafId = 0
  if (disposed) return
  const dt = clamp((now - lastTime) / 1000, 0.001, 0.033)
  lastTime = now
  const bound = selectedBound()
  const targetCentre = bound ? centreOf(bound) : motion.x
  const targetSpan = bound?.width ?? motion.span

  if (!dragging) {
    stepSpring('x', 'xV', targetCentre, dt, 320, 30, 1)
    stepSpring('span', 'spanV', targetSpan, dt, 320, 30, 1)
  }

  const opening = open.value
  const stiffness = opening ? 520 : 260
  const damping = opening ? 34 : 30
  const mass = opening ? 0.7 : 1
  stepSpring('stretch', 'stretchV', opening ? props.pressScale : 1, dt, stiffness, damping, mass)
  stepSpring('rest', 'restV', opening ? 0 : 1, dt, stiffness, damping, mass)
  stepSpring('shadow', 'shadowV', opening ? 1 : 0, dt, stiffness, damping, mass)

  // 速度越快胶囊越扁长，回正时的弹簧过冲带出果冻般的抖动。
  const speed = Math.abs(dragging ? motion.spanV : motion.xV)
  const squishTarget = -0.075 * (1 - Math.exp(-speed / 900))
  stepSpring('squish', 'squishV', squishTarget, dt, 240, 17, 1)

  const settled =
    (dragging ||
      (Math.abs(motion.x - targetCentre) < 0.015 &&
        Math.abs(motion.xV) < 0.15 &&
        Math.abs(motion.span - targetSpan) < 0.015 &&
        Math.abs(motion.spanV) < 0.15)) &&
    Math.abs(motion.stretch - (opening ? props.pressScale : 1)) < 0.0005 &&
    Math.abs(motion.stretchV) < 0.002 &&
    Math.abs(motion.rest - (opening ? 0 : 1)) < 0.0005 &&
    Math.abs(motion.restV) < 0.002 &&
    Math.abs(motion.shadow - (opening ? 1 : 0)) < 0.001 &&
    Math.abs(motion.shadowV) < 0.003 &&
    Math.abs(motion.squish) < 0.0005 &&
    Math.abs(motion.squishV) < 0.004

  if (settled) {
    if (!dragging) {
      motion.x = targetCentre
      motion.xV = 0
      motion.span = targetSpan
      motion.spanV = 0
    }
    motion.stretch = opening ? props.pressScale : 1
    motion.stretchV = 0
    motion.rest = opening ? 0 : 1
    motion.restV = 0
    motion.shadow = opening ? 1 : 0
    motion.shadowV = 0
    motion.squish = 0
    motion.squishV = 0
    return
  }
  rafId = requestAnimationFrame(tick)
}

function kick() {
  if (disposed || rafId) return
  lastTime = performance.now()
  rafId = requestAnimationFrame(tick)
}

function openGlass() {
  if (settleTimer !== undefined) {
    window.clearTimeout(settleTimer)
    settleTimer = undefined
  }
  if (!open.value) {
    open.value = true
    motion.squishV += 0.55
  }
  kick()
}

function closeGlassSoon() {
  if (settleTimer !== undefined) window.clearTimeout(settleTimer)
  settleTimer = window.setTimeout(() => {
    settleTimer = undefined
    if (disposed || pointerActive) return
    open.value = false
    motion.squishV -= 0.8
    kick()
  }, 340)
}

function selectIndex(index: number) {
  const option = props.options[index]
  if (!option || option.disabled || option.value === props.value) return false
  emit('update:value', option.value)
  emit('change', option.value)
  return true
}

function localX(clientX: number) {
  const row = rowRef.value
  if (!row) return clientX
  const rect = row.getBoundingClientRect()
  const scale = row.offsetWidth > 0 ? rect.width / row.offsetWidth : 1
  return (clientX - rect.left) / scale
}

function onPointerDown(event: PointerEvent) {
  if (props.disabled) return
  if (event.pointerType === 'mouse' && event.button !== 0) return
  pointerId = event.pointerId
  pointerStartX = event.clientX
  pointerStartCentre = Number.NaN
  pointerCanDrag = false
  pointerActive = true
  dragging = false
  suppressClick = false
  const bound = selectedBound()
  if (bound) {
    const at = localX(event.clientX)
    if (at >= bound.left && at <= bound.left + bound.width) {
      pointerStartCentre = centreOf(bound)
      pointerCanDrag = true
    }
  }
  openGlass()
}

function onPointerMove(event: PointerEvent) {
  if (event.pointerId !== pointerId || !pointerCanDrag) return
  const row = rowRef.value
  if (!row) return
  const scale = row.offsetWidth > 0 ? row.getBoundingClientRect().width / row.offsetWidth : 1
  const moved = (event.clientX - pointerStartX) / scale
  if (!dragging) {
    if (Math.abs(moved) < 3) return
    dragging = true
    rootRef.value?.setPointerCapture?.(event.pointerId)
    motion.xV = 0
    motion.spanV = 0
  }
  const first = bounds.value[0]
  const last = bounds.value[bounds.value.length - 1]
  if (!first || !last) return
  const low = centreOf(first)
  const high = centreOf(last)
  const limit = pillHeight.value * 0.35
  let centre = pointerStartCentre + moved
  if (centre < low) centre = low - rubberBand(low - centre, limit)
  else if (centre > high) centre = high + rubberBand(centre - high, limit)
  const capsule = capsuleAt(centre)
  motion.x = capsule.centre
  motion.span = capsule.width
}

function endPointer(event: PointerEvent, select: boolean) {
  if (event.pointerId !== pointerId) return
  pointerId = null
  pointerActive = false
  if (dragging) {
    dragging = false
    suppressClick = true
    if (rootRef.value?.hasPointerCapture?.(event.pointerId)) {
      rootRef.value.releasePointerCapture(event.pointerId)
    }
    if (select) {
      const index = nearestTo(motion.x)
      if (index !== activeIndex.value) selectIndex(index)
    }
    window.setTimeout(() => {
      suppressClick = false
    }, 0)
  }
  openGlass()
  closeGlassSoon()
}

function onPointerUp(event: PointerEvent) {
  endPointer(event, true)
}

function onPointerCancel(event: PointerEvent) {
  endPointer(event, false)
}

function onHitClick(index: number) {
  if (suppressClick || dragging) return
  if (selectIndex(index)) {
    openGlass()
    closeGlassSoon()
  }
}

function onHitKeydown(event: KeyboardEvent, index: number) {
  const count = props.options.length
  if (!count) return
  let next = index
  if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = (index + 1) % count
  else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = (index - 1 + count) % count
  else if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = count - 1
  else return
  event.preventDefault()
  for (let tries = 0; tries < count; tries += 1) {
    const candidate = (next + tries) % count
    const option = props.options[candidate]
    if (option && !option.disabled) {
      if (selectIndex(candidate)) {
        openGlass()
        closeGlassSoon()
      }
      void nextTick(() => hitEls[candidate]?.focus())
      return
    }
  }
}

const geometry = computed(() => {
  const pill = pillHeight.value
  const stretch = Math.max(0.2, motion.stretch)
  const factor = 1 - clamp(motion.squish, -0.08, 0.6)
  const span = Math.max(0, motion.span)
  const baseWidth = span + pill * (stretch - 1)
  const lensWidth = Math.max(1, baseWidth * factor)
  const lensHeight = Math.max(1, (pill * stretch) / factor)
  const lensLeft = motion.x - lensWidth / 2
  return {
    lensLeft,
    lensWidth,
    lensHeight,
    rest: clamp(motion.rest, 0, 1),
    shadow: clamp(motion.shadow, 0, 1),
  }
})

const boxStyle = computed(() => ({
  '--toggle-height': `${props.height}px`,
  '--toggle-inset': `${inset.value}px`,
  '--toggle-min-option': `${props.minOptionWidth}px`,
  '--toggle-track-width': `${trackWidth.value}px`,
  '--glass-rest': geometry.value.rest.toFixed(4),
  '--glass-shadow': geometry.value.shadow.toFixed(4),
}))

const lensStyle = computed(() => ({
  width: `${geometry.value.lensWidth}px`,
  height: `${geometry.value.lensHeight}px`,
  transform: `translate3d(${geometry.value.lensLeft.toFixed(2)}px, -50%, 0)`,
}))

const faceStyle = computed(() => ({
  width: `${trackWidth.value}px`,
  transform: `translate3d(${(-geometry.value.lensLeft).toFixed(2)}px, -50%, 0)`,
}))

function hitStyle(index: number) {
  const bound = bounds.value[index]
  if (!bound) return { display: 'none' }
  return { left: `${bound.left}px`, width: `${bound.width}px` }
}

watch(
  () => props.value,
  () => {
    if (!initialised) return
    const bound = selectedBound()
    if (!bound) return
    kick()
  }
)

watch(
  () => [props.options.length, props.height, props.minOptionWidth, props.inset],
  () => {
    void nextTick(measure)
  }
)

let resizeObserver: ResizeObserver | undefined

onMounted(() => {
  measure()
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => measure())
    if (rowRef.value) resizeObserver.observe(rowRef.value)
    for (const option of optionEls) {
      if (option) resizeObserver.observe(option)
    }
  }
})

onBeforeUnmount(() => {
  disposed = true
  if (settleTimer !== undefined) window.clearTimeout(settleTimer)
  if (rafId) cancelAnimationFrame(rafId)
  resizeObserver?.disconnect()
})
</script>

<template>
  <div
    ref="rootRef"
    class="glass-toggle"
    :class="{ 'is-ready': measured, 'is-disabled': disabled }"
    role="group"
    :aria-label="ariaLabel"
    :style="boxStyle"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="onPointerUp"
    @pointercancel="onPointerCancel"
  >
    <div class="glass-toggle__box">
      <div ref="rowRef" class="glass-toggle__row glass-toggle__row--base" aria-hidden="true">
        <span
          v-for="(option, index) in options"
          :key="option.value"
          :ref="element => setOptionEl(index, element)"
          class="glass-toggle__option"
          :data-selected="option.value === value ? '' : undefined"
        >
          <slot
            name="label"
            :option="option"
            :value="option.value"
            :payload="option.payload"
            :active="option.value === value"
          >
            {{ option.label ?? option.value }}
          </slot>
        </span>
      </div>

      <div
        v-if="measured"
        class="glass-toggle__lens"
        :class="{ 'is-open': open }"
        :style="lensStyle"
        aria-hidden="true"
      >
        <span class="glass-toggle__tint" />
        <div class="glass-toggle__clip">
          <div class="glass-toggle__row glass-toggle__row--face" :style="faceStyle">
            <span
              v-for="option in options"
              :key="option.value"
              class="glass-toggle__option"
              :data-selected="option.value === value ? '' : undefined"
            >
              <slot
                name="label"
                :option="option"
                :value="option.value"
                :payload="option.payload"
                :active="option.value === value"
              >
                {{ option.label ?? option.value }}
              </slot>
            </span>
          </div>
        </div>
        <span class="glass-toggle__sheen" />
        <span class="glass-toggle__rim" />
      </div>

      <template v-if="measured">
        <button
          v-for="(option, index) in options"
          :key="option.value"
          :ref="element => setHitEl(index, element)"
          type="button"
          class="glass-toggle__hit"
          :style="hitStyle(index)"
          :disabled="disabled || option.disabled"
          :tabindex="index === activeIndex ? 0 : -1"
          :aria-pressed="index === activeIndex"
          @click="onHitClick(index)"
          @keydown="onHitKeydown($event, index)"
        >
          <span class="glass-toggle__sr">
            <slot
              name="label"
              :option="option"
              :value="option.value"
              :payload="option.payload"
              :active="index === activeIndex"
            >
              {{ option.label ?? option.value }}
            </slot>
          </span>
        </button>
      </template>
    </div>
  </div>
</template>

<style scoped>
.glass-toggle {
  --glass-track: color-mix(
    in srgb,
    var(--ant-color-text, #1f2328) 8%,
    var(--ant-color-bg-container, #fff)
  );
  --glass-label: color-mix(in srgb, var(--ant-color-text, #1f2328) 52%, transparent);
  --glass-selected: color-mix(in srgb, var(--ant-color-text, #1f2328) 93%, transparent);
  --glass-body: var(--ant-color-bg-container, #fff);
  --glass-rim-strong: rgba(255, 255, 255, 0.95);
  --glass-rim-soft: rgba(255, 255, 255, 0.42);
  --glass-sheen-strong: rgba(255, 255, 255, 0.82);
  --glass-sheen-soft: rgba(255, 255, 255, 0.18);
  --glass-shadow-rgb: 15, 23, 42;
  display: inline-block;
  padding: 10px;
  margin: -10px;
  -webkit-tap-highlight-color: transparent;
}

:global(html.dark .glass-toggle) {
  --glass-track: color-mix(in srgb, #ffffff 11%, #18181b);
  --glass-label: rgba(255, 255, 255, 0.58);
  --glass-selected: rgba(255, 255, 255, 0.96);
  --glass-body: #1b1b1f;
  --glass-rim-strong: rgba(255, 255, 255, 0.24);
  --glass-rim-soft: rgba(255, 255, 255, 0.1);
  --glass-sheen-strong: rgba(255, 255, 255, 0.16);
  --glass-sheen-soft: rgba(255, 255, 255, 0.05);
  --glass-shadow-rgb: 0, 0, 0;
}

.glass-toggle__box {
  position: relative;
  display: inline-block;
  height: var(--toggle-height);
  border-radius: 999px;
  background: var(--glass-track);
  box-shadow:
    inset 0 1px 2px rgba(var(--glass-shadow-rgb), 0.08),
    inset 0 -1px 1px var(--glass-rim-soft),
    0 0 0 1px rgba(var(--glass-shadow-rgb), 0.035);
  user-select: none;
  touch-action: pan-y;
}

.glass-toggle__row {
  position: relative;
  display: inline-grid;
  grid-auto-flow: column;
  grid-auto-columns: 1fr;
  box-sizing: border-box;
  width: fit-content;
  height: var(--toggle-height);
  padding: 0 var(--toggle-inset);
  align-items: center;
  pointer-events: none;
}

.glass-toggle__option {
  display: flex;
  box-sizing: border-box;
  min-width: var(--toggle-min-option);
  height: 100%;
  padding: 0 20px;
  align-items: center;
  justify-content: center;
  color: var(--glass-label);
  font-size: 15px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  transition: color 180ms cubic-bezier(0.22, 1, 0.36, 1);
}

.glass-toggle__row--base .glass-toggle__option[data-selected] {
  opacity: calc(1 - var(--glass-rest));
}

.glass-toggle__row--face {
  position: absolute;
  top: 50%;
  left: 0;
  height: var(--toggle-height);
  opacity: var(--glass-rest);
  will-change: transform, opacity;
}

.glass-toggle__row--face .glass-toggle__option {
  color: var(--glass-selected);
}

.glass-toggle__lens {
  position: absolute;
  top: 50%;
  left: 0;
  z-index: 1;
  border-radius: 999px;
  background: transparent;
  box-shadow:
    0 calc(1.5px + var(--glass-shadow) * 2px) calc(5px + var(--glass-shadow) * 8px)
      rgba(var(--glass-shadow-rgb), calc(0.14 + var(--glass-shadow) * 0.05)),
    0 0 calc(1px + var(--glass-shadow) * 1px) rgba(var(--glass-shadow-rgb), 0.06);
  backdrop-filter: blur(8px) saturate(1.18);
  -webkit-backdrop-filter: blur(8px) saturate(1.18);
  pointer-events: none;
  will-change: transform, width, height;
}

.glass-toggle__tint {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: var(--glass-body);
  opacity: var(--glass-rest);
  pointer-events: none;
}

.glass-toggle__clip {
  position: absolute;
  inset: 0;
  overflow: hidden;
  border-radius: inherit;
  pointer-events: none;
}

.glass-toggle__sheen {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background:
    radial-gradient(
      120% 105% at 28% 0%,
      var(--glass-sheen-strong) 0%,
      var(--glass-sheen-soft) 38%,
      transparent 64%
    ),
    linear-gradient(
      180deg,
      var(--glass-sheen-soft) 0%,
      transparent 36%,
      transparent 68%,
      var(--glass-sheen-soft) 100%
    );
  opacity: calc(0.55 + var(--glass-shadow) * 0.25);
  pointer-events: none;
}

.glass-toggle__rim {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  box-shadow:
    inset 0 1px 1.5px var(--glass-rim-strong),
    inset 0 -1.5px 1px var(--glass-rim-soft),
    inset 1px 0 1px var(--glass-rim-soft),
    inset -1px 0 1px rgba(255, 255, 255, 0.22),
    inset 0 0 0 1px var(--glass-rim-soft);
  pointer-events: none;
}

.glass-toggle__hit {
  position: absolute;
  top: 0;
  z-index: 2;
  height: 100%;
  margin: 0;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}

.glass-toggle__hit:focus-visible {
  outline: 2px solid var(--ant-color-primary-border, #1677ff);
  outline-offset: 1px;
}

.glass-toggle__hit:disabled {
  cursor: not-allowed;
}

.glass-toggle__sr {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}

.glass-toggle.is-disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

@media (prefers-reduced-motion: reduce) {
  .glass-toggle__row--face {
    will-change: auto;
  }
}
</style>
