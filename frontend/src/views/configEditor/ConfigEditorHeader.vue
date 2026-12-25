<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowLeftOutlined } from '@ant-design/icons-vue'
import ConfigSourceActions from '@/components/blocks/internal/ConfigSourceActions.vue'
import ConfigEditorHeading from './ConfigEditorHeading.vue'
import ConfigPageActions from '@/components/declarative/ConfigPageActions.vue'
import { useScriptConfigLock } from '@/composables/useScriptConfigLock'
import type { useDeclarativeConfigEditor } from './useDeclarativeConfigEditor'

const props = defineProps<{
  editor: ReturnType<typeof useDeclarativeConfigEditor>
  mode: 'script' | 'user' | 'plan'
  scriptId: string
  userId: string
  title: string
  scriptType: string
  logoSrc: string
}>()
const emit = defineEmits<{ back: [] }>()
const { t } = useI18n()
const { context, activeFields, busy, loading, nativeActions, startNative } = props.editor
const { configLocked } = useScriptConfigLock(() =>
  props.mode === 'user' ? { scriptId: props.scriptId, userId: props.userId } : props.scriptId
)
const locked = computed(
  () => configLocked.value || !!context.value?.locked || busy.value || loading.value
)
const nativeDisabled = computed(() => locked.value || !!activeFields.value.length)
</script>

<template>
  <header class="config-editor-header">
    <ConfigEditorHeading
      :title="title"
      :script-type="scriptType"
      :logo-src="logoSrc"
      :namespace="context?.i18nNamespace ?? ''"
      :scope="mode"
    >
      <slot />
    </ConfigEditorHeading>
    <div class="config-editor-header-actions">
      <ConfigPageActions position="@header" :disabled="locked" />
      <ConfigSourceActions
        :actions="nativeActions"
        :config-label="
          mode === 'user'
            ? t('core.edit.accountScriptConfig')
            : t('core.edit.openConfigWindow', { script: scriptType })
        "
        :view-label="
          mode === 'user' ? t('core.edit.accountScriptView') : t('core.scheduler.mode.scriptView')
        "
        :disabled="nativeDisabled"
        @start="startNative"
      />
      <a-button size="large" @click="emit('back')">
        <template #icon><ArrowLeftOutlined /></template>
        {{ t('core.comp.back') }}
      </a-button>
    </div>
  </header>
</template>

<style scoped>
.config-editor-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  margin-bottom: 24px;
  padding-inline: 8px;
}
.config-editor-header-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 12px;
  flex-shrink: 0;
}
@media (max-width: 900px) {
  .config-editor-header {
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 12px;
    padding-inline: 0;
  }
  .config-editor-header-actions {
    margin-left: auto;
    max-width: 100%;
    gap: 8px;
  }
}
</style>
