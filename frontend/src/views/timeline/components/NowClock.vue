<template>
  <span>{{ text }}</span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useTimelineContext } from '../context'
import { clockText } from './useTimelineWords'

/** 走秒的钟。单独一个组件，每秒只重画这几个字。 */
const { now } = useTimelineContext()
const text = computed(() => {
  const second = Math.floor((now.value * 60 + 1e-3) % 60)
  return `${clockText(now.value)}:${String(second).padStart(2, '0')}`
})
</script>
