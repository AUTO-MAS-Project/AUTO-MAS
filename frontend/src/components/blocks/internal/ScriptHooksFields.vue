<script setup lang="ts">
import { computed } from 'vue'
import '@/components/declarative/declarativeTypography.css'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import FieldLabelWithHint from '@/components/ui/FieldLabelWithHint.vue'
import { SectionCard } from '@/components/ui'
import DeclarativeControl from '@/components/declarative/DeclarativeControl.vue'
import { createDeclarativeI18n } from '@/components/declarative/declarativeI18n'
import { apiErrorMessage } from '@/utils/apiResult'
import type { DeclarativeHint } from '@/composables/useDeclarativeOptions'

const props = defineProps<{
  values: Record<string, unknown>
  errors: Record<string, string>
  disabled?: boolean
  hints?: DeclarativeHint[]
  namespace?: string
}>()
const emit = defineEmits<{
  'update:value': [group: string, field: string, value: unknown]
  commit: [group: string, field: string]
}>()
const { t, te, locale } = useI18n()
const i18n = computed(() =>
  createDeclarativeI18n(t, te, locale.value, props.namespace ?? '', 'user')
)
const pairs = computed(() =>
  ['before', 'after'].flatMap(side => {
    const toggle = props.hints?.find(hint => hint.field === `if_script_${side}_task`)
    const path = props.hints?.find(hint => hint.field === `script_${side}_task`)
    const labelHint = toggle ?? path
    return labelHint ? [{ side, toggle, path, labelHint }] : []
  })
)
const label = (hint: DeclarativeHint) =>
  i18n.value.config(`info.${hint.field}.label`) ?? hint.field ?? ''
const readonly = (hint: DeclarativeHint) => props.disabled || hint.editable === false
function update(hint: DeclarativeHint, value: unknown) {
  if (hint.field && !readonly(hint)) emit('update:value', 'info', hint.field, value)
}
function commit(hint: DeclarativeHint) {
  if (hint.field && !readonly(hint)) emit('commit', 'info', hint.field)
}
async function pickPath(hint: DeclarativeHint) {
  if (!hint.field || readonly(hint)) return
  try {
    const filters =
      !window.electronAPI?.isMacOS && hint.path_extensions?.length
        ? [{ name: label(hint), extensions: hint.path_extensions }]
        : undefined
    const selected =
      hint.path_kind === 'folder'
        ? await window.electronAPI.selectFolder()
        : (await window.electronAPI.selectFile(filters))?.[0]
    if (selected) {
      update(hint, selected)
      commit(hint)
    }
  } catch (error) {
    message.error(apiErrorMessage(error, t('core.comp.couldNotPickFile')))
  }
}
</script>

<template>
  <SectionCard
    v-if="pairs.length"
    variant="plain"
    :title="i18n.config('info.script_hooks.label')"
    class="config-script-hooks"
  >
    <a-form layout="vertical" class="user-script-hooks">
      <a-form-item
        v-for="pair in pairs"
        :key="pair.side"
        :validate-status="errors[`info.${pair.path?.field}`] ? 'error' : undefined"
        :help="errors[`info.${pair.path?.field}`]"
      >
        <template #label>
          <FieldLabelWithHint
            variant="form"
            :text="label(pair.labelHint)"
            :hint="i18n.tip('info', pair.labelHint)"
          />
        </template>
        <div class="hook-row">
          <DeclarativeControl
            v-if="pair.toggle"
            :component="pair.toggle.component"
            :label="label(pair.toggle)"
            :model-value="values[pair.toggle.field!]"
            :disabled="readonly(pair.toggle)"
            @update:model-value="update(pair.toggle, $event)"
            @commit="commit(pair.toggle)"
            @blur="commit(pair.toggle)"
          />
          <DeclarativeControl
            v-if="pair.path"
            class="hook-picker"
            :component="pair.path.component"
            :label="label(pair.path)"
            :path-kind="pair.path.path_kind"
            :model-value="values[pair.path.field!]"
            :disabled="readonly(pair.path)"
            @update:model-value="update(pair.path, $event)"
            @commit="commit(pair.path)"
            @blur="commit(pair.path)"
            @pick="pickPath(pair.path)"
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
