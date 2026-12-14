<script setup lang="ts">
import WebhookManager from '@/components/blocks/internal/WebhookManager.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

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
