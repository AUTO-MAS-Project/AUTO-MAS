<script setup lang="ts">
import { computed, type Component } from 'vue'
import FluidCursor from '@/core/appearance/inspira/FluidCursorOfficial.vue'
import SleekLineCursor from '@/core/appearance/inspira/SleekLineCursor.vue'
import { useCursorEffectStore } from '@/core/appearance/cursorEffectStore'
import { usePerformanceStore } from '@/core/appearance/performance'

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
