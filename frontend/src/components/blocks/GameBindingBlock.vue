<script setup lang="ts">
import ExecutionSessionBlock from './ExecutionSessionBlock.vue'
import GameBindingFields from './internal/GameBindingFields.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

defineProps<{ panel: PluginPanelContext }>()
</script>

<template>
  <GameBindingFields
    v-if="panel.target.scriptId"
    variant="section"
    :script-id="panel.target.scriptId"
    :immediate="!panel.editPhase"
    :namespace="`plugins.${panel.mount.pluginName}.config`"
  />
  <ExecutionSessionBlock :panel="panel" />
</template>
