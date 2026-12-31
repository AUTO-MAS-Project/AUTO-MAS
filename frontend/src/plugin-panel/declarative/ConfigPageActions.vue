<script setup lang="ts">
import { computed, inject } from 'vue'
import DeclarativeControl from './DeclarativeControl.vue'
import { pageActionsKey, type PageActionPosition } from './declarativeLayout'

const props = defineProps<{ position: PageActionPosition; disabled?: boolean }>()
const actions = inject(pageActionsKey, null)
const buttons = computed(() => actions?.value.filter(action => action.position === props.position))
</script>

<template>
  <DeclarativeControl
    v-for="{ key, control, run } in buttons"
    :key="key"
    v-bind="control"
    :disabled="disabled || control.disabled"
    @update:model-value="run"
  />
</template>
