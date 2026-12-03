<script setup lang="ts">
import GameBindingSection from '@/components/GameBindingSection.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

defineProps<{ panel: PluginPanelContext }>()
</script>

<template>
  <GameBindingSection
    v-if="panel.target.scriptId"
    variant="section"
    :script-id="panel.target.scriptId"
  />
</template>
