<script setup lang="ts">
defineProps<{
  mode: 'mas' | 'manual'
  masLabel: string
  manualLabel: string
  masHint: string
  manualHint: string
  disabled: boolean
}>()

defineEmits<{ change: [mode: 'mas' | 'manual'] }>()
</script>

<template>
  <a-space-compact>
    <a-button
      size="small"
      :type="mode === 'mas' ? 'primary' : 'default'"
      :aria-pressed="mode === 'mas'"
      :disabled="disabled"
      :title="masHint"
      @click="$emit('change', 'mas')"
    >
      {{ masLabel }}
    </a-button>
    <a-button
      size="small"
      :type="mode === 'manual' ? 'primary' : 'default'"
      :aria-pressed="mode === 'manual'"
      :disabled="disabled"
      :title="manualHint"
      @click="$emit('change', 'manual')"
    >
      {{ manualLabel }}
    </a-button>
  </a-space-compact>
</template>
