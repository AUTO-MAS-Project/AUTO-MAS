<script setup lang="ts">
import DeclarativeGroup from './DeclarativeGroup.vue'
import type { PluginPanelContext } from '@/plugin-host/runtime/usePluginUiRuntime'

defineProps<{ panel: PluginPanelContext }>()
</script>

<template>
  <DeclarativeGroup :panel="panel" :groups="['notify']" />
</template>
