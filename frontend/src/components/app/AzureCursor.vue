<script setup lang="ts">
import { useEventListener } from '@vueuse/core'
import { shallowRef } from 'vue'

type CursorMark = {
  id: number
  x: number
  y: number
  kind: 'trail' | 'ripple'
}

const TRAIL_INTERVAL_MS = 24
const TRAIL_DISTANCE_PX = 10
const MAX_MARKS = 24
const particles = [
  { angle: -24, distance: 43, triangle: true },
  { angle: 28, distance: 39, triangle: false },
  { angle: 81, distance: 36, triangle: true },
  { angle: 139, distance: 44, triangle: false },
  { angle: 186, distance: 40, triangle: true },
  { angle: 239, distance: 45, triangle: true },
]

const marks = shallowRef<CursorMark[]>([])
let nextId = 0
let lastTrail: { x: number; y: number; time: number } | undefined

function addMark(event: PointerEvent, kind: CursorMark['kind']) {
  const mark = { id: nextId++, x: event.clientX, y: event.clientY, kind }
  marks.value = [...marks.value.slice(-(MAX_MARKS - 1)), mark]
}

function removeMark(id: number) {
  marks.value = marks.value.filter(mark => mark.id !== id)
}

function handlePointerMove(event: PointerEvent) {
  if (!event.isPrimary || event.pointerType === 'touch') return

  const { clientX: x, clientY: y, timeStamp: time } = event
  if (
    lastTrail &&
    (time - lastTrail.time < TRAIL_INTERVAL_MS ||
      Math.hypot(x - lastTrail.x, y - lastTrail.y) < TRAIL_DISTANCE_PX)
  ) {
    return
  }

  lastTrail = { x, y, time }
  addMark(event, 'trail')
}

function handlePointerDown(event: PointerEvent) {
  if (event.isPrimary && event.button === 0) addMark(event, 'ripple')
}

useEventListener(window, 'pointermove', handlePointerMove, { capture: true, passive: true })
useEventListener(window, 'pointerdown', handlePointerDown, { capture: true, passive: true })
</script>

<template>
  <div class="azure-cursor" aria-hidden="true">
    <div
      v-for="mark in marks"
      :key="mark.id"
      class="azure-mark"
      :class="mark.kind === 'ripple' ? 'azure-ripple' : 'azure-trail'"
      :style="{ left: `${mark.x}px`, top: `${mark.y}px` }"
      @animationend.self="removeMark(mark.id)"
    >
      <template v-if="mark.kind === 'ripple'">
        <span class="azure-ring" />
        <span class="azure-ring azure-ring-inner" />
        <span
          v-for="particle in particles"
          :key="particle.angle"
          class="azure-particle"
          :class="{ 'azure-particle-triangle': particle.triangle }"
          :style="{ '--angle': `${particle.angle}deg`, '--distance': `${particle.distance}px` }"
        />
      </template>
    </div>
  </div>
</template>

<style scoped>
.azure-cursor {
  --azure-blue: #168acb;
  --azure-ice: #a5e7ff;
  position: fixed;
  inset: 0;
  z-index: 50;
  overflow: hidden;
  pointer-events: none;
}

:global(html.dark) .azure-cursor {
  --azure-blue: #65d2ff;
  --azure-ice: #e0f7ff;
}

.azure-mark,
.azure-ring,
.azure-particle {
  position: absolute;
}

.azure-trail {
  width: 5px;
  height: 5px;
  border: 1px solid var(--azure-blue);
  background: var(--azure-ice);
  translate: -50% -50%;
  rotate: 45deg;
  animation: azure-trail-fade 230ms ease-out both;
}

.azure-ripple {
  animation: azure-ripple-fade 420ms ease-out both;
}

.azure-ring {
  width: 58px;
  height: 58px;
  translate: -50% -50%;
  border: 1.5px solid var(--azure-blue);
  border-radius: 50%;
  box-shadow: 0 0 0 1px var(--azure-ice);
  animation: azure-ring-expand 420ms cubic-bezier(0.16, 1, 0.3, 1) both;
}

.azure-ring-inner {
  width: 40px;
  height: 40px;
  border-width: 1px;
  box-shadow: none;
  opacity: 0.5;
}

.azure-particle {
  width: 5px;
  height: 5px;
  translate: -50% -50%;
  border: 1px solid var(--azure-blue);
  background: var(--azure-ice);
  animation: azure-particle-scatter 420ms cubic-bezier(0.16, 1, 0.3, 1) both;
}

.azure-particle-triangle {
  width: 9px;
  height: 7px;
  border: 0;
  background: var(--azure-blue);
  clip-path: polygon(0 0, 100% 50%, 0 100%, 23% 50%);
}

@keyframes azure-trail-fade {
  from {
    opacity: 0.8;
    scale: 1;
  }
  to {
    opacity: 0;
    scale: 0.25;
  }
}

@keyframes azure-ripple-fade {
  0%,
  15% {
    opacity: 0.95;
  }
  100% {
    opacity: 0;
  }
}

@keyframes azure-ring-expand {
  from {
    scale: 0.18;
  }
  to {
    scale: 1;
  }
}

@keyframes azure-particle-scatter {
  from {
    transform: rotate(var(--angle)) translateX(9px) scale(0.5);
  }
  to {
    transform: rotate(var(--angle)) translateX(var(--distance)) scale(0.85);
  }
}
</style>
