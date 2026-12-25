<script setup lang="ts">
import WebhookManager from '@/plugin-host/widgets/WebhookManager.vue'
import type { PluginPanelContext } from '@/plugin-host/runtime/usePluginUiRuntime'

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
