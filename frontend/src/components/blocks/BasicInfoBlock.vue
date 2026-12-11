<script setup lang="ts">
import { QuestionCircleOutlined } from '@ant-design/icons-vue'
import { computed, onScopeDispose, reactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FieldLabelWithHint, SectionCard } from '@/components/ui'
import UserAccountHeading from '@/components/blocks/internal/UserAccountHeading.vue'
import UserBasicInfoFields from '@/components/blocks/internal/UserBasicInfoFields.vue'
import { parseStatusTagList } from '@/composables/useStatusTag'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'
import type { UserAccountHeadingOptions } from '@/types/userEditor'

type BasicInfoExtraFieldLayout = {
  field: string
  label?: string
  hint?: string
  tooltip?: string[]
  grid?: { xs?: number; md?: number; startRow?: boolean }
}

export type BasicInfoExtraField = BasicInfoExtraFieldLayout &
  (
    | {
        type?: 'text' | 'password' | 'select'
        placeholder?: string
        options?: Array<{ label: string; value: string }>
      }
    | { type: 'tag'; placeholder?: never; options?: never }
  )

const props = withDefaults(
  defineProps<{
    panel: PluginPanelContext
    heading?: UserAccountHeadingOptions
    extraFields?: Array<string | BasicInfoExtraField>
  }>(),
  { extraFields: () => [] }
)

const { t } = useI18n()
let active = true
onScopeDispose(() => {
  active = false
})
const disabled = computed(() => props.panel.locked.value || props.panel.busy.value)
const info = computed(() => props.panel.values.value.Info ?? {})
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
      if (extra.type === 'tag') continue
      const val = src[extra.field]
      local.extras[extra.field] = val == null ? '' : String(val)
    }
  },
  { immediate: true, deep: true }
)

async function saveField(field: string, value: unknown) {
  const panel = props.panel
  const result = await panel.saveConfig([{ group: 'Info', field, value }], 'commit')
  if (active && panel === props.panel && !result.ok) {
    panel.notify('error', result.message || t('core.plugins.saveFailed'))
  }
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
  const rawValue = info.value[extra.field]
  return {
    ...extra,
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
    options: derivedOptions,
    tags:
      extra.type === 'tag'
        ? parseStatusTagList(typeof rawValue === 'string' ? rawValue : undefined)
        : [],
  }
}

const extraRows = computed(() => {
  const fields = normalizedExtras.value.map(resolveExtraMeta)
  const rows: Array<typeof fields> = []
  let row: typeof fields = []
  for (const field of fields) {
    if (field.grid?.startRow && row.length) {
      rows.push(row)
      row = []
    }
    row.push(field)
  }
  if (row.length) rows.push(row)
  return rows
})
</script>

<template>
  <SectionCard variant="plain" :title="t('core.edit.basicInfo')">
    <template v-if="heading" #leading>
      <UserAccountHeading :user-name="local.Name" :options="heading" />
    </template>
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
      <a-row
        v-for="row in extraRows"
        :key="row[0]?.field"
        :gutter="24"
        class="basic-info-extra-row"
      >
        <a-col
          v-for="extra in row"
          :key="extra.field"
          :xs="extra.grid?.xs ?? 24"
          :md="extra.grid?.md ?? (normalizedExtras.length <= 2 ? 12 : 8)"
        >
          <a-form-item>
            <template #label>
              <span v-if="extra.tooltip?.length" class="basic-info-rich-label">
                {{ extra.label }}
                <a-tooltip :trigger="['hover', 'focus']">
                  <template #title>
                    <div class="basic-info-tooltip">{{ extra.tooltip.join('\n') }}</div>
                  </template>
                  <QuestionCircleOutlined
                    class="basic-info-tooltip-icon"
                    tabindex="0"
                    :aria-label="extra.tooltip.join(' ')"
                  />
                </a-tooltip>
              </span>
              <FieldLabelWithHint v-else :text="extra.label" :hint="extra.hint" variant="form" />
            </template>
            <a-space v-if="extra.type === 'tag'" wrap>
              <a-tag
                v-for="(tag, index) in extra.tags"
                :key="index"
                :title="tag.text"
                :color="tag.color"
              >
                {{ tag.text }}
              </a-tag>
              <a-tag v-if="!extra.tags.length" color="default">-</a-tag>
            </a-space>
            <a-select
              v-else-if="extra.type === 'select'"
              v-model:value="local.extras[extra.field]"
              :options="extra.options"
              :placeholder="extra.placeholder"
              :disabled="disabled"
              size="large"
              @change="saveField(extra.field, local.extras[extra.field])"
            />
            <a-input-password
              v-else-if="extra.type === 'password'"
              v-model:value="local.extras[extra.field]"
              :placeholder="extra.placeholder"
              :disabled="disabled"
              size="large"
              autocomplete="off"
              @blur="saveField(extra.field, local.extras[extra.field])"
            />
            <a-input
              v-else
              v-model:value="local.extras[extra.field]"
              :placeholder="extra.placeholder"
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

.basic-info-rich-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.basic-info-tooltip-icon:focus-visible {
  outline: 2px solid var(--ant-color-primary);
  border-radius: 3px;
}

.basic-info-tooltip {
  line-height: 1.6;
  white-space: pre-line;
}
</style>
