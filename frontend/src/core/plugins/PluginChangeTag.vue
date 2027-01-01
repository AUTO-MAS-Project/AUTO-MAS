<script setup lang="ts">
import { useI18n } from 'vue-i18n'

defineProps<{ action: 'install' | 'update' | 'uninstall'; temporary?: boolean }>()
const { t } = useI18n()
const colors = { install: 'success', update: 'processing', uninstall: 'error' }
</script>

<template>
  <a-tag :color="colors[action]">
    {{ t(`bootstrap.pluginBatch.${temporary && action === 'uninstall' ? 'temporary' : action}`) }}
  </a-tag>
</template>
