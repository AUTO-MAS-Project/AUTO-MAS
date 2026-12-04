<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { PluginStatus } from '../pluginCenterModel'
import StatusTag from './StatusTag.vue'

/** 插件主状态；不认识的状态显示原值、用中性颜色。 */
defineProps<{ status: PluginStatus }>()
const { t } = useI18n()
</script>

<template>
  <StatusTag :tone="status.tone" :role="status.tone === 'processing' ? 'status' : undefined">{{
    status.labelKey ? t(status.labelKey) : status.raw
  }}</StatusTag>
</template>
