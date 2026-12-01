<!--
  AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
  Copyright © 2025-2026 AUTO-MAS Team
-->

<template>
  <!-- Token 获取整体并入 SignFlow 插件后，这里只保留一张指向插件的说明卡 -->
  <SectionCard class="tokens-migrated">
    <template #title>{{ t('core.mystery.tokens.migratedTitle') }}</template>
    <a-typography-paragraph>
      {{ t('core.mystery.tokens.migratedDescription') }}
    </a-typography-paragraph>
    <a-button type="primary" @click="navigateTo('/plugins/signflow/settings')">
      {{ t('core.mystery.tokens.migratedAction') }}
    </a-button>
  </SectionCard>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { navigateTo } from '@/router'
import { SectionCard } from '@/components/ui'

const { t } = useI18n()
</script>

<style scoped>
.tokens-migrated {
  max-width: 520px;
}
</style>
