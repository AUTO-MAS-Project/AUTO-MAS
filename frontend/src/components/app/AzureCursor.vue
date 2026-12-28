<script setup lang="ts">
import { onMounted, onUnmounted, useTemplateRef } from 'vue'
import { useEventListener } from '@vueuse/core'

type Point = { x: number; y: number; time: number }
type TrailPoint = Point & { dragging: boolean }
type Pulse = Point & { angle: number }
type Shard = Point & { dx: number; dy: number; size: number; inverted: boolean }

const TRAIL_MS = 185
const PULSE_MS = 390
const SHARD_MS = 385
const SHARD_SPACING_PX = 52
const MAX_STEP_PX = 240
const TAP_SHARDS = 5
const TURN = 2 * Math.PI
const canvas = useTemplateRef<HTMLCanvasElement>('canvas')
const trail: TrailPoint[] = []
const pulses: Pulse[] = []
const shards: Shard[] = []
let frame: number | null = null
let trailPointerId: number | undefined
let distanceToShard = SHARD_SPACING_PX
let scale = 1

function resize() {
  const element = canvas.value
  if (!element) return
  scale = Math.min(window.devicePixelRatio, 2)
  element.width = Math.round(element.clientWidth * scale)
  element.height = Math.round(element.clientHeight * scale)
  element.getContext('2d')?.setTransform(scale, 0, 0, scale, 0, 0)
}

function scheduleDraw() {
  if (frame === null) frame = requestAnimationFrame(draw)
}

function resetTrail(pointerId?: number) {
  trail.length = 0
  trailPointerId = pointerId
  distanceToShard = SHARD_SPACING_PX
}

function scatter(origin: Point, direction: number, distance: number, size: number) {
  shards.push({
    ...origin,
    dx: Math.cos(direction) * distance,
    dy: Math.sin(direction) * distance,
    size,
    inverted: Math.random() < 0.5,
  })
  if (shards.length > 48) shards.shift()
}

function press(event: PointerEvent) {
  if (!event.isPrimary || event.button !== 0) return
  const origin = { x: event.clientX, y: event.clientY, time: performance.now() }
  const angle = Math.random() * TURN
  pulses.push({ ...origin, angle })
  if (pulses.length > 6) pulses.shift()
  for (let i = 0; i < TAP_SHARDS; i++) {
    const direction = angle + (i * TURN) / TAP_SHARDS + Math.random() * 0.8
    scatter(origin, direction, 47 + Math.random() * 16, 12 + Math.random() * 10)
  }
  resetTrail(event.pointerId)
  trail.push({ ...origin, dragging: true })
  scheduleDraw()
}

function move(event: PointerEvent) {
  if (!event.isPrimary) return
  // 鼠标、触屏和触控笔可以各有一个主指针，切换时从新的位置起笔。
  if (event.pointerId !== trailPointerId || !trail.length) resetTrail(event.pointerId)
  const dragging = (event.buttons & 1) !== 0
  const point = { x: event.clientX, y: event.clientY, time: performance.now(), dragging }
  const last = trail[trail.length - 1]
  if (last) {
    const dx = point.x - last.x
    const dy = point.y - last.y
    const distance = Math.hypot(dx, dy)
    if (distance < 1) return
    // 窗口切换或指针跳转时断开光带，避免在两处之间划过整条直线。
    if (point.time - last.time >= TRAIL_MS || distance > MAX_STEP_PX) {
      resetTrail(event.pointerId)
    } else if (dragging) {
      // 按距离插值，让低采样率下的快速拖动也能均匀留下碎片。
      while (distanceToShard <= distance) {
        const t = distanceToShard / distance
        const side = Math.random() < 0.5 ? 1 : -1
        scatter(
          { x: last.x + dx * t, y: last.y + dy * t, time: point.time },
          Math.atan2(dy, dx) + (side * Math.PI) / 2,
          6 + Math.random() * 19,
          7 + Math.random() * 9
        )
        distanceToShard += SHARD_SPACING_PX
      }
      distanceToShard -= distance
    }
  }
  trail.push(point)
  if (trail.length > 80) trail.shift()
  scheduleDraw()
}

function drawTrail(ctx: CanvasRenderingContext2D, now: number, dark: boolean) {
  if (trail.length < 2) return
  const ribbon = new Path2D()
  // 沿轨迹法线展开两侧轮廓，越旧的采样点越窄。
  const right = []
  for (let i = 0; i < trail.length; i++) {
    const point = trail[i]
    const before = trail[i - 1] ?? point
    const after = trail[i + 1] ?? point
    const angle = Math.atan2(after.y - before.y, after.x - before.x)
    const strength = 1 - (now - point.time) / TRAIL_MS
    const halfWidth = (point.dragging ? 2.5 : 0.9) * strength * Math.min(1, i / 3)
    const dx = Math.sin(angle) * halfWidth
    const dy = Math.cos(angle) * halfWidth
    ribbon.lineTo(point.x + dx, point.y - dy)
    right.push({ x: point.x - dx, y: point.y + dy })
  }
  for (const p of right.reverse()) ribbon.lineTo(p.x, p.y)
  ribbon.closePath()

  const head = trail[trail.length - 1]
  ctx.save()
  ctx.globalAlpha = (head.dragging ? 1 : 0.58) * (1 - (now - head.time) / TRAIL_MS)
  ctx.shadowColor = dark ? '#00bdff' : '#059bff'
  ctx.shadowBlur = 11 * scale
  ctx.fillStyle = dark ? '#58ebff' : '#0db6ff'
  ctx.fill(ribbon)
  ctx.shadowBlur = 5 * scale
  ctx.fill(ribbon)
  ctx.shadowBlur = 0
  ctx.strokeStyle = dark ? '#c6ffff' : '#b5f9ff'
  ctx.lineWidth = head.dragging ? 1.1 : 0.6
  ctx.beginPath()
  for (const point of trail) ctx.lineTo(point.x, point.y)
  ctx.stroke()
  ctx.restore()
}

// 两端收尖的弧光，退场时弧长随旋转缩短。
function crescent(radius: number, start: number, sweep: number, width: number) {
  const path = new Path2D()
  path.arc(0, 0, radius, start, start + sweep)
  for (let step = 24; step >= 0; step--) {
    const t = step / 24
    const angle = start + sweep * t
    const r = radius - width * Math.sin(Math.PI * t)
    path.lineTo(r * Math.cos(angle), r * Math.sin(angle))
  }
  return path
}

function drawPulse(ctx: CanvasRenderingContext2D, pulse: Pulse, now: number, dark: boolean) {
  const t = (now - pulse.time) / PULSE_MS
  const radius = 16 + 40 * (1 - (1 - t) ** 3.6)
  ctx.save()
  ctx.translate(pulse.x, pulse.y)

  if (t < 0.53) {
    const glow = ctx.createRadialGradient(0, 0, 0, 0, 0, radius)
    glow.addColorStop(0, dark ? '#579aff' : '#469fff')
    glow.addColorStop(0.82, '#66b6ff')
    glow.addColorStop(1, '#b5faff')
    ctx.fillStyle = glow
    ctx.globalAlpha = (dark ? 0.92 : 0.53) * Math.min(1, (0.53 - t) / 0.23)
    ctx.beginPath()
    ctx.arc(0, 0, radius, 0, TURN)
    ctx.fill()
  }

  const fade = Math.min(1, (1 - t) * 3)
  const sweep = Math.PI * Math.min(1.12, (1 - t) * 1.85)
  const rotation = pulse.angle + t * 3.5
  const arcs = new Path2D()
  arcs.addPath(crescent(radius + 2, rotation, sweep, 5.3))
  arcs.addPath(crescent(radius, rotation + Math.PI, sweep, 4.6))
  arcs.addPath(crescent(radius + 6, rotation + 0.65, sweep * 0.6, 1.3))
  ctx.globalAlpha = fade
  ctx.shadowColor = '#008dff'
  ctx.shadowBlur = 11 * scale
  ctx.strokeStyle = dark ? '#47eaff' : '#22baff'
  ctx.lineWidth = dark ? 1.4 : 1.8
  ctx.stroke(arcs)
  ctx.fillStyle = dark ? '#f4ffff' : '#ecfcff'
  ctx.shadowBlur = 4 * scale
  ctx.fill(arcs)
  ctx.restore()
}

function drawShard(ctx: CanvasRenderingContext2D, shard: Shard, now: number, dark: boolean) {
  const t = (now - shard.time) / SHARD_MS
  const travel = 1 - (1 - t) ** 8
  const size = shard.size * Math.min(1, t * 6, (1 - t) * 3.5)
  const x = shard.x + shard.dx * travel
  const y = shard.y + shard.dy * travel
  const height = size * (shard.inverted ? -0.86 : 0.86)
  ctx.save()
  ctx.globalAlpha = Math.min(1, (1 - t) * 1.65)
  ctx.beginPath()
  ctx.moveTo(x, y - height * 0.62)
  ctx.lineTo(x - size / 2, y + height * 0.38)
  ctx.lineTo(x + size / 2, y + height * 0.38)
  ctx.closePath()
  ctx.shadowBlur = 4 * scale
  ctx.shadowColor = '#0daaff'
  const tint = Math.max(0, (t - 0.28) / 0.72)
  ctx.fillStyle = `rgb(${245 - tint * 204}, ${255 - tint * 57}, 255)`
  ctx.fill()
  if (!dark) {
    ctx.strokeStyle = '#26aff5'
    ctx.stroke()
  }
  ctx.restore()
}

// 动效全部淡出后停止请求帧，下次指针事件再启动。
function draw() {
  frame = null
  const element = canvas.value
  const ctx = element?.getContext('2d')
  if (!element || !ctx) return
  const now = performance.now()
  const dark = document.documentElement.classList.contains('dark')
  ctx.clearRect(0, 0, element.width / scale, element.height / scale)
  while (trail.length && now - trail[0].time >= TRAIL_MS) trail.shift()
  while (pulses.length && now - pulses[0].time >= PULSE_MS) pulses.shift()
  while (shards.length && now - shards[0].time >= SHARD_MS) shards.shift()
  drawTrail(ctx, now, dark)
  for (const pulse of pulses) drawPulse(ctx, pulse, now, dark)
  for (const shard of shards) drawShard(ctx, shard, now, dark)
  if (trail.length || pulses.length || shards.length) scheduleDraw()
}

function clear() {
  if (frame !== null) cancelAnimationFrame(frame)
  frame = null
  resetTrail()
  pulses.length = 0
  shards.length = 0
  const element = canvas.value
  element?.getContext('2d')?.clearRect(0, 0, element.width, element.height)
}

onMounted(resize)
onUnmounted(clear)
useEventListener(window, 'pointerdown', press, { capture: true, passive: true })
useEventListener(window, 'pointermove', move, { capture: true, passive: true })
useEventListener(window, 'pointercancel', event => {
  if (event.pointerId === trailPointerId) clear()
})
useEventListener(document, 'pointerleave', event => {
  // 触屏抬起也会触发 pointerleave，保留刚发出的点击动画。
  if (event.pointerType === 'mouse' && event.pointerId === trailPointerId) clear()
})
useEventListener(window, 'blur', clear)
useEventListener(window, 'resize', resize)
</script>

<template>
  <canvas ref="canvas" class="azure-cursor" aria-hidden="true" />
</template>

<style scoped>
.azure-cursor {
  position: fixed;
  inset: 0;
  z-index: 50;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
</style>
