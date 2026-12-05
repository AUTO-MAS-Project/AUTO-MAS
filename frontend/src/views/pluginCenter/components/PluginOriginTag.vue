<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import StatusTag from './StatusTag.vue'

/** 「官方」「本地」标识；两者都不是时不渲染。本地优先于官方。 */
defineProps<{ official: boolean; local?: boolean }>()
const { t } = useI18n()
</script>

<template>
  <StatusTag v-if="local">{{ t('core.plugins.badge.local') }}</StatusTag>
  <StatusTag v-else-if="official" tone="processing">{{
    t('core.plugins.badge.official')
  }}</StatusTag>
</template>
