<script setup lang="ts">
import type { Component } from 'vue'
import { useI18n } from 'vue-i18n'
import FieldLabelWithHint from '@/components/FieldLabelWithHint.vue'
import { OptionCapsule, SectionCard } from '@/components/ui'

withDefaults(
  defineProps<{
    ready: boolean
    enabled: boolean
    channel: 'stable' | 'beta'
    cdk: string
    title: string
    hint: string
    cdkHint: string
    variant?: 'plain' | 'card'
    icon?: Component
  }>(),
  { variant: 'plain', icon: undefined }
)
const emit = defineEmits<{
  enabled: [value: boolean]
  channel: [value: 'stable' | 'beta']
  cdk: [value: string]
  saveCdk: []
}>()
const { t } = useI18n()
</script>

<template>
  <SectionCard :variant="variant" :title="title" :icon="icon">
    <a-row :gutter="24">
      <a-col :span="$slots['package-mode'] ? 6 : 8">
        <a-form-item :label="t('core.edit.updateChannel')">
          <OptionCapsule
            :value="channel"
            :disabled="!ready"
            :options="[
              { label: t('core.setting.channel.stable'), value: 'stable' },
              { label: t('core.setting.channel.beta'), value: 'beta' },
            ]"
            @change="emit('channel', $event as 'stable' | 'beta')"
            :aria-label="t('core.edit.updateChannel')"
            block
          />
        </a-form-item>
      </a-col>
      <a-col :span="$slots['package-mode'] ? 6 : 8">
        <a-form-item>
          <template #label>
            <FieldLabelWithHint
              :text="t('core.edit.updateTakeoverSwitch')"
              :hint="hint"
              variant="form"
            />
          </template>
          <a-switch
            :checked="enabled"
            size="large"
            :disabled="!ready"
            @change="(value: boolean) => emit('enabled', value)"
          />
        </a-form-item>
      </a-col>
      <slot name="package-mode" />
      <a-col :span="$slots['package-mode'] ? 6 : 8">
        <a-form-item>
          <template #label>
            <FieldLabelWithHint
              :text="t('core.edit.updateTakeoverCdk')"
              :hint="cdkHint"
              variant="form"
            />
          </template>
          <a-input-password
            :value="cdk"
            :placeholder="t('core.edit.updateTakeoverCdkPlaceholder')"
            size="large"
            class="modern-input"
            autocomplete="off"
            :disabled="!ready || !enabled"
            @update:value="(value: string) => emit('cdk', value)"
            @blur="emit('saveCdk')"
          />
          <slot name="cdk-status" />
        </a-form-item>
      </a-col>
    </a-row>
  </SectionCard>
</template>

<style scoped src="@/styles/scriptEditForm.css"></style>
<style scoped src="@/styles/scriptEdit.css"></style>
