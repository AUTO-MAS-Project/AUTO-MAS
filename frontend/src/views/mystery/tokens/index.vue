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
    <a-button type="primary" :loading="opening" @click="openSignFlowSettings">
      {{ t('core.mystery.tokens.migratedAction') }}
    </a-button>
  </SectionCard>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { navigateTo } from '@/router'
import { SectionCard } from '@/components/ui'
import { usePluginApi } from '@/composables/usePluginApi'
import { apiErrorMessage } from '@/utils/apiResult'
import { resolveSignFlowSettingsTarget } from './signflowEntry'

const { t } = useI18n()
const api = usePluginApi()
const opening = ref(false)

async function openSignFlowSettings() {
  if (opening.value) return
  opening.value = true
  try {
    const registry = await api.getRegistry()
    const target = resolveSignFlowSettingsTarget(registry.data)
    if (!target.installed) message.info(t('core.mystery.tokens.migratedNotInstalled'))
    await navigateTo(target.path)
  } catch (error) {
    message.error(apiErrorMessage(error, t('core.plugins.loadFailed')))
  } finally {
    opening.value = false
  }
}
</script>

<style scoped>
.tokens-migrated {
  max-width: 520px;
}
</style>
