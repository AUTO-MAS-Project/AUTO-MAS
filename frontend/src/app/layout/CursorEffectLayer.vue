<script setup lang="ts">
import { computed, type Component } from 'vue'
import FluidCursor from '@/host/appearance/inspira/FluidCursorOfficial.vue'
import SleekLineCursor from '@/host/appearance/inspira/SleekLineCursor.vue'
import { useCursorEffectStore } from '@/host/appearance/cursorEffectStore'
import { usePerformanceStore } from '@/host/appearance/performance'

const cursorEffectStore = useCursorEffectStore()
const performanceStore = usePerformanceStore()

const effectComponent = computed<Component | null>(() => {
  if (cursorEffectStore.effect === 'sleek-line') {
    return SleekLineCursor
  }

  if (cursorEffectStore.effect === 'fluid') {
    return FluidCursor
  }

  return null
})
</script>

<template>
  <component :is="effectComponent" v-if="effectComponent && !performanceStore.isLowPower" />
</template>
