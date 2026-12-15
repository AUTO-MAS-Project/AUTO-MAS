<script setup lang="ts">
import { QuestionCircleOutlined } from '@ant-design/icons-vue'
import { computed, onScopeDispose, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FieldLabelWithHint, SectionCard } from '@/components/ui'
import DocLink from '@/components/DocLink.vue'
import UserAccountHeading from '@/components/blocks/internal/UserAccountHeading.vue'
import DeclarativeField from '@/components/declarative/DeclarativeField.vue'
import { createDeclarativeI18n } from '@/components/declarative/declarativeI18n'
import { useDeclarativeOptions, type DeclarativeHint } from '@/composables/useDeclarativeOptions'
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

const { t, te, locale } = useI18n()
let active = true
onScopeDispose(() => {
  active = false
})
const disabled = computed(() => props.panel.locked.value || props.panel.busy.value)
const info = computed(() => props.panel.values.value.info ?? {})
const docUrl = computed(() => {
  const url = props.panel.t('info.doc')
  return url === 'info.doc' ? undefined : url
})
const infoHints = computed(
  () => props.panel.groups.value.find(group => group.name === 'info')?.hints ?? []
)
const namespace = computed(() => `plugins.${props.panel.mount.pluginName}.config`)
const i18n = computed(() => createDeclarativeI18n(t, te, locale.value, namespace.value, 'user'))
const primaryHints = computed(() =>
  ['name', 'remained_day'].flatMap(field => infoHints.value.filter(hint => hint.field === field))
)
const enabledHint = computed(() => infoHints.value.find(hint => hint.field === 'enabled'))
const notesHint = computed(() => infoHints.value.find(hint => hint.field === 'notes'))
// 回读可以更新其他字段，尚未提交或正在排队的输入保留到该字段保存成功。
const edits = ref<Record<string, unknown>>({})
const basicValues = computed(() => ({ ...info.value, ...edits.value }))
watch(
  () => props.panel,
  () => {
    edits.value = {}
  }
)
const options = useDeclarativeOptions(
  computed(() => ({
    uid: props.panel.target.configUid,
    pluginName: props.panel.mount.pluginName,
    info: basicValues.value,
    ui: { hints: { info: infoHints.value } },
  }))
)
function basicBindings(hint: DeclarativeHint) {
  const field = hint.field ?? ''
  const state = options.stateFor('info', hint)
  return {
    hint,
    group: 'info',
    namespace: namespace.value,
    scope: 'user' as const,
    value: basicValues.value[field],
    options: options.optionsFor('info', hint).map(option => ({
      ...option,
      label: i18n.value.config(`info.${field}.options.${option.value}`) ?? option.label,
    })),
    error: props.panel.fieldErrors.value[`info.${field}`],
    disabled: disabled.value,
    loading: state?.loading.value,
    onBlur: () => saveField(field),
    onCommit: () => saveField(field),
    'onUpdate:value': (value: unknown) => {
      edits.value[field] = value
    },
  }
}

const normalizedExtras = computed<BasicInfoExtraField[]>(() =>
  props.extraFields.map(item => (typeof item === 'string' ? { field: item } : item))
)

async function saveField(field: string) {
  if (!Object.prototype.hasOwnProperty.call(edits.value, field)) return
  const value = edits.value[field]
  const panel = props.panel
  const result = await panel.saveConfig([{ group: 'info', field, value }], 'commit')
  if (!active || panel !== props.panel) return
  if (result.ok) {
    if (Object.is(edits.value[field], value)) delete edits.value[field]
  } else {
    panel.notify('error', result.message || t('core.plugins.saveFailed'))
  }
}

function resolveExtraMeta(extra: BasicInfoExtraField) {
  const hint = infoHints.value.find(h => h.field === extra.field)
  const translateOption = (value: string, fallback?: string) => {
    const key = `info.${extra.field}.options.${value}`
    const translated = props.panel.t(key)
    return translated !== key ? translated : (fallback ?? value)
  }
  const derivedOptions =
    extra.options ??
    hint?.options?.map(opt => ({
      value: String(opt.value),
      label: translateOption(String(opt.value), opt.label),
    }))

  const rawValue = info.value[extra.field]
  return {
    ...extra,
    readonly: hint?.editable === false,
    type:
      extra.type ??
      (hint?.secret || hint?.masked || hint?.component === 'password'
        ? 'password'
        : hint?.component === 'select' || hint?.component === 'ref-select' || derivedOptions?.length
          ? 'select'
          : 'text'),
    label: extra.label ?? i18n.value.config(`info.${extra.field}.label`) ?? extra.field,
    hint:
      extra.hint ??
      i18n.value.config(`info.${extra.field}.tip`) ??
      i18n.value.config(`info.${extra.field}.description`) ??
      hint?.description ??
      undefined,
    options: derivedOptions,
    tags: extra.type === 'tag' ? parseStatusTagList(rawValue) : [],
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
    <template v-if="docUrl || enabledHint" #actions>
      <DocLink v-if="docUrl" :url="docUrl!" icon-only entry-source="script" />
      <DeclarativeField v-if="enabledHint" hide-label v-bind="basicBindings(enabledHint)" />
    </template>
    <template v-if="heading" #leading>
      <UserAccountHeading :user-name="String(info.name ?? '')" :options="heading" />
    </template>
    <a-form layout="vertical" class="basic-info-block-form">
      <a-row v-if="primaryHints.length" :gutter="24" class="basic-info-primary-row">
        <a-col
          v-for="hint in primaryHints"
          :key="hint.field"
          :xs="24"
          :md="24 / primaryHints.length"
        >
          <DeclarativeField v-bind="basicBindings(hint)" />
        </a-col>
      </a-row>
      <DeclarativeField
        v-if="notesHint"
        class="basic-info-notes"
        v-bind="basicBindings(notesHint)"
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
              :value="String(basicValues[extra.field] ?? '')"
              @update:value="edits[extra.field] = $event"
              :options="extra.options"
              :placeholder="extra.placeholder"
              :disabled="disabled || extra.readonly"
              size="large"
              @change="saveField(extra.field)"
            />
            <a-input-password
              v-else-if="extra.type === 'password'"
              :value="String(basicValues[extra.field] ?? '')"
              @update:value="edits[extra.field] = $event"
              :placeholder="extra.placeholder"
              :disabled="disabled || extra.readonly"
              size="large"
              autocomplete="off"
              @blur="saveField(extra.field)"
            />
            <a-input
              v-else
              :value="String(basicValues[extra.field] ?? '')"
              @update:value="edits[extra.field] = $event"
              :placeholder="extra.placeholder"
              :disabled="disabled || extra.readonly"
              size="large"
              autocomplete="off"
              @blur="saveField(extra.field)"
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
