<script setup lang="ts">
import { computed, type Component } from 'vue'
import { usePreferredReducedMotion } from '@vueuse/core'
import AzureCursor from '@/components/app/AzureCursor.vue'
import FluidCursor from '@/components/inspira/FluidCursorOfficial.vue'
import SleekLineCursor from '@/components/inspira/SleekLineCursor.vue'
import { useCursorEffectStore } from '@/stores/cursorEffect'
import { usePerformanceStore } from '@/stores/performance'

const cursorEffectStore = useCursorEffectStore()
const performanceStore = usePerformanceStore()
const reducedMotion = usePreferredReducedMotion()

const effectComponent = computed<Component | null>(() => {
  if (cursorEffectStore.effect === 'sleek-line') {
    return SleekLineCursor
  }

  if (cursorEffectStore.effect === 'fluid') {
    return FluidCursor
  }

  if (cursorEffectStore.effect === 'azure' && reducedMotion.value !== 'reduce') {
    return AzureCursor
  }

  return null
})
</script>

<template>
  <component :is="effectComponent" v-if="effectComponent && !performanceStore.isLowPower" />
</template>
