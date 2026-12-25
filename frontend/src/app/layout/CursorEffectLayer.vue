<script setup lang="ts">
import { computed, type Component } from 'vue'
import FluidCursor from '@/platform/appearance/inspira/FluidCursorOfficial.vue'
import SleekLineCursor from '@/platform/appearance/inspira/SleekLineCursor.vue'
import { useCursorEffectStore } from '@/platform/appearance/cursorEffectStore'
import { usePerformanceStore } from '@/platform/appearance/performance'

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
