<script setup lang="ts">
import { computed, useSlots } from 'vue'
import ConfigLockPanel from '@/modules/scripts/components/ConfigLockPanel.vue'
import GameBindingFields from '@/plugin-host/widgets/GameBindingFields.vue'
import ScriptEditHeader from '@/modules/scripts/components/ScriptEditHeader.vue'
import { ConfigEditShell } from '@/shared/ui'
import type { ScriptType } from '@/platform/scripts/script'
import { SCRIPT_LOGOS } from '@/platform/scripts/scriptLogos'
import { SCRIPT_METADATA } from '@/platform/scripts/scriptMetadata'

interface EditForm {
  model: Record<string, any>
  rules?: Record<string, any>
}

const props = withDefaults(
  defineProps<{
    scriptId: string
    scriptName?: string
    loading: boolean
    header: {
      scriptType: ScriptType
      title?: string
      docUrl?: string
      logoSrc?: string
      logoAlt?: string
      logoFallbackSrc?: string
      cancelDisabled?: boolean
    }
    form: EditForm
    bodyForm?: EditForm
    formLabel?: string
    bindingVisible?: boolean
  }>(),
  { scriptName: undefined, bindingVisible: true, bodyForm: undefined, formLabel: undefined }
)

const emit = defineEmits<{ cancel: [] }>()
const slots = useSlots()
const heroLogo = computed(
  () =>
    props.header.logoSrc ?? SCRIPT_LOGOS[props.header.scriptType] ?? SCRIPT_METADATA.General.logo
)
const heroTitle = computed(
  () => props.scriptName?.trim() || props.header.title || props.header.scriptType
)
const hasBodySlots = computed(() =>
  Boolean(
    slots['script-config'] ||
    slots['game-config'] ||
    slots['game-update'] ||
    slots.run ||
    slots['program-update'] ||
    slots.advanced
  )
)
</script>

<template>
  <ConfigEditShell :surface="true">
    <template #header>
      <ScriptEditHeader v-bind="header" @cancel="emit('cancel')">
        <template v-if="$slots['extra-actions']" #extra-actions>
          <slot name="extra-actions" />
        </template>
        <template v-if="$slots['after-doc-actions']" #after-doc-actions>
          <slot name="after-doc-actions" />
        </template>
      </ScriptEditHeader>
    </template>

    <ConfigLockPanel
      :script-id="scriptId"
      content-class="script-edit-content"
      :role="formLabel ? 'form' : undefined"
      :aria-label="formLabel"
    >
      <div class="editor-hero-heading">
        <img :src="heroLogo" :alt="header.scriptType" class="editor-hero-icon" />
        <div class="editor-hero-meta">
          <div class="editor-hero-title-row">
            <h1>{{ heroTitle }}</h1>
            <a-tag color="blue" class="editor-hero-tag">{{ header.scriptType }}</a-tag>
          </div>
        </div>
      </div>
      <slot name="notice" />
      <a-spin :spinning="loading">
        <slot name="before-basic" />
        <a-form :model="form.model" :rules="form.rules" layout="vertical" class="config-form">
          <slot name="basic" />
        </a-form>
        <div v-show="bindingVisible">
          <GameBindingFields variant="section" :script-id="scriptId" />
        </div>
        <a-form
          v-if="hasBodySlots"
          :model="(bodyForm ?? form).model"
          :rules="(bodyForm ?? form).rules"
          layout="vertical"
          class="config-form"
        >
          <slot name="script-config" />
          <slot name="game-config" />
          <slot name="game-update" />
          <slot name="run" />
          <slot name="program-update" />
          <slot name="advanced" />
        </a-form>
        <slot name="after-form" />
      </a-spin>
    </ConfigLockPanel>

    <template v-if="$slots.overlay" #overlay>
      <slot name="overlay" />
    </template>
  </ConfigEditShell>
</template>

<style scoped>
.script-edit-content {
  flex: 1;
  width: 100%;
}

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

.config-form :deep(.ant-form-item) {
  margin-bottom: 18px;
}
</style>
