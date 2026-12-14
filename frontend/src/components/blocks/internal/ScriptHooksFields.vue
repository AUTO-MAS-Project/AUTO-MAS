<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import FieldLabelWithHint from '@/components/ui/FieldLabelWithHint.vue'
import PathPickerField from '@/components/ui/PathPickerField.vue'
import { SectionCard } from '@/components/ui'
import { apiErrorMessage } from '@/utils/apiResult'

const props = defineProps<{
  values: Record<string, unknown>
  errors: Record<string, string>
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:value': [group: string, field: string, value: unknown]
  commit: [group: string, field: string]
}>()

const { t } = useI18n()

const beforeEnabled = computed(() => Boolean(props.values.IfScriptBeforeTask))
const afterEnabled = computed(() => Boolean(props.values.IfScriptAfterTask))
const beforePath = computed(() => String(props.values.ScriptBeforeTask ?? ''))
const afterPath = computed(() => String(props.values.ScriptAfterTask ?? ''))

function toggle(field: 'IfScriptBeforeTask' | 'IfScriptAfterTask', checked: unknown) {
  emit('update:value', 'Info', field, Boolean(checked))
  emit('commit', 'Info', field)
}

async function pickScript(field: 'ScriptBeforeTask' | 'ScriptAfterTask') {
  try {
    const selected = await window.electronAPI?.selectFile([
      { name: t('core.comp.executables'), extensions: ['exe', 'bat', 'cmd', 'ps1'] },
      { name: t('core.comp.scriptFiles'), extensions: ['py', 'js', 'sh'] },
      { name: t('core.comp.allFiles'), extensions: ['*'] },
    ])
    if (selected?.length) {
      emit('update:value', 'Info', field, selected[0])
      emit('commit', 'Info', field)
    }
  } catch (error) {
    message.error(apiErrorMessage(error, t('core.comp.couldNotPickFile')))
  }
}
</script>

<template>
  <SectionCard variant="plain" :title="t('core.comp.extraScripts')">
    <a-form layout="vertical" class="user-script-hooks">
      <a-form-item
        :validate-status="errors['Info.ScriptBeforeTask'] ? 'error' : undefined"
        :help="errors['Info.ScriptBeforeTask']"
      >
        <template #label>
          <FieldLabelWithHint
            variant="form"
            :text="t('core.comp.runScriptBeforeTask')"
            :hint="t('core.comp.runCustomScriptBefore')"
          />
        </template>
        <div class="hook-row">
          <a-switch
            :checked="beforeEnabled"
            :disabled="disabled"
            @change="(checked: unknown) => toggle('IfScriptBeforeTask', checked)"
          />
          <PathPickerField
            :model-value="beforePath"
            mode="file"
            size="large"
            :placeholder="t('core.comp.pickScriptFile')"
            :pick-label="t('core.comp.pickFile')"
            :disabled="disabled || !beforeEnabled"
            class="hook-picker"
            @pick="pickScript('ScriptBeforeTask')"
          />
        </div>
      </a-form-item>

      <a-form-item
        :validate-status="errors['Info.ScriptAfterTask'] ? 'error' : undefined"
        :help="errors['Info.ScriptAfterTask']"
      >
        <template #label>
          <FieldLabelWithHint
            variant="form"
            :text="t('core.comp.runScriptAfterTask')"
            :hint="t('core.comp.runCustomScriptAfter')"
          />
        </template>
        <div class="hook-row">
          <a-switch
            :checked="afterEnabled"
            :disabled="disabled"
            @change="(checked: unknown) => toggle('IfScriptAfterTask', checked)"
          />
          <PathPickerField
            :model-value="afterPath"
            mode="file"
            size="large"
            :placeholder="t('core.comp.pickScriptFile')"
            :pick-label="t('core.comp.pickFile')"
            :disabled="disabled || !afterEnabled"
            class="hook-picker"
            @pick="pickScript('ScriptAfterTask')"
          />
        </div>
      </a-form-item>
    </a-form>
  </SectionCard>
</template>

<style scoped>
.user-script-hooks :deep(.ant-form-item:last-child) {
  margin-bottom: 0;
}

.hook-row {
  display: flex;
  align-items: center;
  gap: 16px;
}

.hook-picker {
  flex: 1;
  min-width: 0;
}
</style>
