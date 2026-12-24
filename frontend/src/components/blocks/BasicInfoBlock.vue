<script setup lang="ts">
import { QuestionCircleOutlined } from '@ant-design/icons-vue'
import { computed, onScopeDispose, reactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FieldLabelWithHint, SectionCard } from '@/components/ui'
import DocLink from '@/components/DocLink.vue'
import UserAccountHeading from '@/components/blocks/internal/UserAccountHeading.vue'
import { accountFieldName, useAccountPanel } from '@/components/blocks/internal/legacyAccount'
import DeclarativeField from '@/components/declarative/DeclarativeField.vue'
import '@/components/declarative/declarativeTypography.css'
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
const { account, legacy } = useAccountPanel(() => props.panel)
const disabled = computed(() => props.panel.locked.value || props.panel.busy.value)
const info = computed(() => account.value.values.value.info ?? {})
const docUrl = computed(() => {
  const url = props.panel.t('info.doc')
  return url === 'info.doc' ? undefined : url
})
const infoHints = computed(
  () => account.value.groups.value.find(group => group.name === 'info')?.hints ?? []
)
const namespace = computed(() => `plugins.${props.panel.mount.pluginName}.config`)
const i18n = computed(() => createDeclarativeI18n(t, te, locale.value, namespace.value, 'user'))
const primaryHints = computed(() =>
  ['name', 'remained_day'].flatMap(field => infoHints.value.filter(hint => hint.field === field))
)
const enabledHint = computed(() => infoHints.value.find(hint => hint.field === 'enabled'))
const notesHint = computed(() => infoHints.value.find(hint => hint.field === 'notes'))
const basicValues = reactive<Record<string, unknown>>({})
watch(info, value => Object.assign(basicValues, value), { immediate: true, deep: true })
const options = useDeclarativeOptions(
  computed(() => ({
    uid: props.panel.target.configUid,
    pluginName: props.panel.mount.pluginName,
    info: basicValues,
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
    value: basicValues[field],
    options: options.optionsFor('info', hint).map(option => ({
      ...option,
      label: i18n.value.config(`info.${field}.options.${option.value}`) ?? option.label,
    })),
    error: account.value.fieldErrors.value[`info.${field}`],
    disabled: disabled.value,
    loading: state?.loading.value,
    onBlur: () => !props.panel.editPhase && saveField(field, basicValues[field]),
    onCommit: () => !props.panel.editPhase && saveField(field, basicValues[field]),
    'onUpdate:value': (value: unknown) => {
      basicValues[field] = value
      if (props.panel.editPhase) void saveField(field, value)
      // 大写字段的账号名边输入边写草稿，页头标题随之更新；失焦时再提交。
      else if (legacy.value.info && field === 'name')
        void account.value.saveConfig([{ group: 'info', field, value }], 'draft')
    },
  }
}

const local = reactive<{
  name: string
  extras: Record<string, string>
}>({
  name: '',
  extras: {},
})

const normalizedExtras = computed<BasicInfoExtraField[]>(() =>
  props.extraFields.map(item => {
    const extra = typeof item === 'string' ? { field: item } : item
    return { ...extra, field: accountFieldName(legacy.value, 'info', extra.field) }
  })
)

watch(
  [info, normalizedExtras],
  ([src, extras]) => {
    local.name = String(src.name ?? '')
    for (const extra of extras) {
      if (extra.type === 'tag') continue
      const val = src[extra.field]
      local.extras[extra.field] = val == null ? '' : String(val)
    }
  },
  { immediate: true, deep: true }
)

function editExtra(field: string, value: string) {
  local.extras[field] = value
  if (props.panel.editPhase) void saveField(field, value)
}

async function saveField(field: string, value: unknown) {
  const panel = props.panel
  const result = await account.value.saveConfig(
    [{ group: 'info', field, value }],
    panel.editPhase ?? 'commit'
  )
  if (active && panel === props.panel && !result.ok) {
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
  <SectionCard variant="plain" class="config-info-section" :title="t('core.edit.basicInfo')">
    <template v-if="docUrl || enabledHint" #actions>
      <DocLink v-if="docUrl" :url="docUrl!" entry-source="script" />
      <DeclarativeField v-if="enabledHint" hide-label v-bind="basicBindings(enabledHint)" />
    </template>
    <template v-if="heading" #leading>
      <UserAccountHeading :user-name="local.name" :options="heading" />
    </template>
    <a-form layout="vertical" class="basic-info-block-form">
      <a-row v-if="primaryHints.length" :gutter="[24, 24]" class="basic-info-primary-row">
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
        :gutter="[24, 24]"
        class="basic-info-extra-row"
      >
        <a-col
          v-for="extra in row"
          :key="extra.field"
          :xs="extra.grid?.xs ?? 24"
          :md="extra.grid?.md ?? (normalizedExtras.length <= 2 ? 12 : 8)"
        >
          <a-form-item
            :help="account.fieldErrors.value[`info.${extra.field}`]"
            :validate-status="
              account.fieldErrors.value[`info.${extra.field}`] ? 'error' : undefined
            "
          >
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
              :disabled="disabled || extra.readonly"
              size="large"
              @change="saveField(extra.field, local.extras[extra.field])"
            />
            <a-input-password
              v-else-if="extra.type === 'password'"
              :value="local.extras[extra.field]"
              :placeholder="extra.placeholder"
              :disabled="disabled || extra.readonly"
              size="large"
              autocomplete="off"
              @update:value="editExtra(extra.field, $event)"
              @blur="!panel.editPhase && saveField(extra.field, local.extras[extra.field])"
            />
            <a-input
              v-else
              :value="local.extras[extra.field]"
              :placeholder="extra.placeholder"
              :disabled="disabled || extra.readonly"
              size="large"
              autocomplete="off"
              @update:value="editExtra(extra.field, $event)"
              @blur="!panel.editPhase && saveField(extra.field, local.extras[extra.field])"
            />
          </a-form-item>
        </a-col>
      </a-row>
      <slot />
    </a-form>
  </SectionCard>
</template>

<style scoped>
.basic-info-block-form {
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.basic-info-extra-row :deep(.ant-form-item) {
  margin-bottom: 0;
}

.basic-info-extra-row :deep(.ant-form-item-explain-error) {
  padding-top: 8px;
  font-size: 12px;
  line-height: 20px;
}

.basic-info-rich-label {
  font-size: var(--config-field-label-size);
  line-height: var(--config-field-label-line-height);
  font-weight: 600;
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
