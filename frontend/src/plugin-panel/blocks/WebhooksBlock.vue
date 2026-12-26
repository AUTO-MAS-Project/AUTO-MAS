<script setup lang="ts">
import WebhookManager from '@/plugin-panel/widgets/WebhookManager.vue'
import type { PluginPanelContext } from '@/plugin-panel/runtime/usePluginUiRuntime'

defineProps<{ panel: PluginPanelContext }>()
</script>

<template>
  <WebhookManager
    v-if="panel.target.scriptId && panel.target.userId"
    :key="panel.target.userId"
    mode="user"
    :script-id="panel.target.scriptId"
    :user-id="panel.target.userId"
  />
</template>
