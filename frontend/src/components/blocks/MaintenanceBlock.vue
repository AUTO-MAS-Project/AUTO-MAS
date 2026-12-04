<script setup lang="ts">
import ScriptMaintenance from '@/components/blocks/internal/ScriptMaintenance.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

withDefaults(
  defineProps<{
    panel: PluginPanelContext
    targets?: 'script' | 'account' | 'both'
  }>(),
  { targets: 'account' }
)
</script>

<template>
  <ScriptMaintenance
    v-if="panel.target.scriptId"
    :script-id="panel.target.scriptId"
    :targets="targets"
    :disabled="panel.locked.value || panel.busy.value"
  />
</template>
