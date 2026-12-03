<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FieldLabelWithHint, SectionCard } from '@/components/ui'
import UserBasicInfoFields from '@/components/UserBasicInfoFields.vue'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

export interface BasicInfoExtraField {
  field: string
  label?: string
  hint?: string
  type?: 'text' | 'password' | 'select'
  placeholder?: string
  options?: Array<{ label: string; value: string }>
}

const props = withDefaults(
  defineProps<{
    panel: PluginPanelContext
    extraFields?: Array<string | BasicInfoExtraField>
  }>(),
  { extraFields: () => [] }
)

const { t } = useI18n()
const disabled = computed(() => props.panel.locked.value || props.panel.busy.value)
const info = computed<Record<string, unknown>>(
  () => (props.panel.values.value.Info as Record<string, unknown> | undefined) ?? {}
)
const infoHints = computed(
  () => props.panel.groups.value.find(group => group.name === 'Info')?.hints ?? []
)

const local = reactive<{
  Name: string
  Status: boolean
  RemainedDay: number
  Notes: string
  extras: Record<string, string>
}>({
  Name: '',
  Status: true,
  RemainedDay: -1,
  Notes: '',
  extras: {},
})

const normalizedExtras = computed<BasicInfoExtraField[]>(() =>
  props.extraFields.map(item => (typeof item === 'string' ? { field: item } : item))
)

watch(
  [info, normalizedExtras],
  ([src, extras]) => {
    local.Name = String(src.Name ?? '')
    local.Status = src.Status !== false
    local.RemainedDay = typeof src.RemainedDay === 'number' ? src.RemainedDay : -1
    local.Notes = String(src.Notes ?? '')
    for (const extra of extras) {
      const val = src[extra.field]
      local.extras[extra.field] = val == null ? '' : String(val)
    }
  },
  { immediate: true, deep: true }
)

async function saveField(field: string, value: unknown) {
  await props.panel.saveConfig([{ group: 'Info', field, value }], 'commit')
}

function resolveExtraMeta(extra: BasicInfoExtraField) {
  const hint = infoHints.value.find(h => h.field === extra.field)
  const translateOption = (value: string, fallback?: string) => {
    const key = `Info.${extra.field}.options.${value}`
    const translated = props.panel.t(key)
    return translated !== key ? translated : (fallback ?? value)
  }
  const derivedOptions =
    extra.options ??
    hint?.options?.map(opt => ({
      value: String(opt.value),
      label: translateOption(String(opt.value), opt.label),
    }))

  const labelKey = `Info.${extra.field}.label`
  const descKey = `Info.${extra.field}.description`
  const translatedLabel = props.panel.t(labelKey)
  const translatedDesc = props.panel.t(descKey)
  const fallbackLabel =
    extra.field === 'Id'
      ? t('core.edit.accountId')
      : extra.field === 'Password'
        ? t('core.edit.password')
        : extra.field === 'Server'
          ? t('core.edit.server')
          : extra.field
  return {
    type:
      extra.type ??
      (extra.field === 'Password' || (extra.field !== 'Id' && hint?.secret)
        ? 'password'
        : extra.field === 'Server' || derivedOptions?.length
          ? 'select'
          : 'text'),
    label: extra.label ?? (translatedLabel !== labelKey ? translatedLabel : fallbackLabel),
    hint:
      extra.hint ?? (translatedDesc !== descKey ? translatedDesc : hint?.description || undefined),
    placeholder: extra.placeholder,
    options: derivedOptions,
  }
}
</script>

<template>
  <SectionCard variant="plain" :title="t('core.edit.basicInfo')">
    <a-form layout="vertical" class="basic-info-block-form">
      <UserBasicInfoFields
        v-model:user-name="local.Name"
        v-model:status="local.Status"
        v-model:remained-day="local.RemainedDay"
        v-model:notes="local.Notes"
        :disabled="disabled"
        @save-name="saveField('Name', local.Name)"
        @save-status="saveField('Status', local.Status)"
        @save-days="saveField('RemainedDay', local.RemainedDay)"
        @save-notes="saveField('Notes', local.Notes)"
      />
      <a-row v-if="normalizedExtras.length" :gutter="24" class="basic-info-extra-row">
        <a-col
          v-for="extra in normalizedExtras"
          :key="extra.field"
          :xs="24"
          :md="normalizedExtras.length <= 2 ? 12 : 8"
        >
          <a-form-item>
            <template #label>
              <FieldLabelWithHint
                :text="resolveExtraMeta(extra).label"
                :hint="resolveExtraMeta(extra).hint"
                variant="form"
              />
            </template>
            <a-select
              v-if="resolveExtraMeta(extra).type === 'select'"
              v-model:value="local.extras[extra.field]"
              :options="resolveExtraMeta(extra).options"
              :placeholder="resolveExtraMeta(extra).placeholder"
              :disabled="disabled"
              size="large"
              @change="saveField(extra.field, local.extras[extra.field])"
            />
            <a-input-password
              v-else-if="resolveExtraMeta(extra).type === 'password'"
              v-model:value="local.extras[extra.field]"
              :placeholder="resolveExtraMeta(extra).placeholder"
              :disabled="disabled"
              size="large"
              autocomplete="off"
              @blur="saveField(extra.field, local.extras[extra.field])"
            />
            <a-input
              v-else
              v-model:value="local.extras[extra.field]"
              :placeholder="resolveExtraMeta(extra).placeholder"
              :disabled="disabled"
              size="large"
              autocomplete="off"
              @blur="saveField(extra.field, local.extras[extra.field])"
            />
          </a-form-item>
        </a-col>
      </a-row>
      <slot />
    </a-form>
  </SectionCard>
</template>

<style scoped>
.basic-info-extra-row :deep(.ant-form-item) {
  margin-bottom: 16px;
}

.basic-info-extra-row :deep(.ant-form-item-label > label),
.basic-info-extra-row :deep(.field-label-form) {
  font-size: 14px;
  font-weight: 600;
}
</style>
