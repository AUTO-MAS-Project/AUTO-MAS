<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { LoadingOutlined } from '@ant-design/icons-vue'
import { SCRIPT_METADATA } from '@/utils/scriptMetadata'
import { fallbackToMaaFWLogo } from '@/utils/maafwProjectIcon'

defineProps<{
  title: string
  scriptType: string
  logoSrc: string
  showAutoSaveHint?: boolean
  saving?: boolean
}>()

const { t } = useI18n()
</script>

<template>
  <div class="editor-hero-heading">
    <img
      :src="logoSrc"
      :alt="scriptType"
      class="editor-hero-icon"
      @error="fallbackToMaaFWLogo($event, SCRIPT_METADATA.General.logo)"
    />
    <div class="editor-hero-meta">
      <div class="editor-hero-title-row">
        <h1>{{ title }}</h1>
        <a-tag color="blue" class="editor-hero-tag">{{ scriptType }}</a-tag>
      </div>
      <span v-if="showAutoSaveHint || saving" class="editor-hero-status">
        <LoadingOutlined v-if="saving" spin />
        {{ saving ? t('core.edit.savingNow') : t('core.edit.maaEndAutoSaveHint') }}
      </span>
    </div>
  </div>
</template>

<style scoped>
.editor-hero-heading {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 24px;
}

.editor-hero-icon {
  width: 44px;
  height: 44px;
  border-radius: 10px;
  object-fit: contain;
  flex-shrink: 0;
}

.editor-hero-meta {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.editor-hero-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.editor-hero-title-row h1 {
  margin: 0;
  font-size: 24px;
  font-weight: 600;
  line-height: 1.3;
  color: var(--ant-color-text-heading);
  overflow-wrap: anywhere;
}

.editor-hero-tag {
  margin: 0;
}

.editor-hero-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--ant-color-text-tertiary);
}
</style>
