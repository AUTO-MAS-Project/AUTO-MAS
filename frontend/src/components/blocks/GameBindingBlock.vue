<script setup lang="ts">
import GameBindingFields from './internal/GameBindingFields.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

defineProps<{ panel: PluginPanelContext }>()
</script>

<template>
  <GameBindingFields
    v-if="panel.target.scriptId"
    variant="section"
    :script-id="panel.target.scriptId"
    :namespace="`plugins.${panel.mount.pluginName}.config`"
  />
</template>
