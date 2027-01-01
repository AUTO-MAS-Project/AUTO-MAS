<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import SelectableOptionCard from '@/core/ui/SelectableOptionCard.vue'
import SelectableOptionList from '@/core/ui/SelectableOptionList.vue'
import type { UploadSubmissionMode } from '../uploadPrecheck'

defineProps<{
  mode: UploadSubmissionMode
  rememberPreference: boolean
  disabled: boolean
}>()

const emit = defineEmits<{
  'update:mode': [value: UploadSubmissionMode]
  'update:rememberPreference': [value: boolean]
}>()

const { t } = useI18n()

function handleModeChange(value: string | null) {
  if (value === 'preview' || value === 'direct') emit('update:mode', value)
}
</script>

<template>
  <section class="mode-section">
    <div class="mode-head">
      <span class="mode-label">{{ t('core.themeStore.upload.mode.title') }}</span>
      <a-checkbox
        :checked="rememberPreference"
        :disabled="disabled"
        @update:checked="emit('update:rememberPreference', Boolean($event))"
      >
        <span class="mode-remember">{{ t('core.themeStore.upload.mode.remember') }}</span>
      </a-checkbox>
    </div>

    <SelectableOptionList
      :model-value="mode"
      class="mode-cards"
      :aria-label="t('core.themeStore.upload.mode.title')"
      @update:model-value="handleModeChange"
    >
      <SelectableOptionCard
        value="preview"
        align="start"
        :selected="mode === 'preview'"
        :disabled="disabled"
        :title="t('core.themeStore.upload.mode.previewTitle')"
        :description="t('core.themeStore.upload.mode.previewDesc')"
      >
        <template #meta>
          <a-tag color="blue" :bordered="false" class="mode-card-tag">
            {{ t('core.themeStore.upload.mode.recommended') }}
          </a-tag>
        </template>
      </SelectableOptionCard>

      <SelectableOptionCard
        value="direct"
        align="start"
        :selected="mode === 'direct'"
        :disabled="disabled"
        :title="t('core.themeStore.upload.mode.directTitle')"
        :description="t('core.themeStore.upload.mode.directDesc')"
      >
        <template #meta>
          <a-tag :bordered="false" class="mode-card-tag">
            {{ t('core.themeStore.upload.mode.fastBadge') }}
          </a-tag>
        </template>
      </SelectableOptionCard>
    </SelectableOptionList>
  </section>
</template>

<style scoped>
.mode-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mode-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
}

.mode-label {
  color: var(--ant-color-text);
  font-weight: 600;
}

.mode-remember {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
}

.mode-section .mode-cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.mode-section .mode-card-tag {
  align-self: flex-start;
  margin-top: 4px;
  margin-inline-end: 0;
}

@media (max-width: 600px) {
  .mode-section .mode-cards {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
