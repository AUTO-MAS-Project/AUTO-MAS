<script setup lang="ts">
import { pathFilters } from '@/shared/utils/scriptFileFilters'
import { computed, inject } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import type { DeclarativeHint, DeclarativeOption } from '@/plugin-host/declarative/useDeclarativeOptions'
import DeclarativeControl from './DeclarativeControl.vue'
import { createDeclarativeI18n, type DeclarativeI18nScope } from './declarativeI18n'
import FieldLabelWithHint from '@/shared/ui/FieldLabelWithHint.vue'
import { apiErrorMessage } from '@/platform/api/apiResult'
import { PANEL_CONTEXT_KEY, PANEL_REGISTRY_KEY } from '../composition/registry'

const props = withDefaults(
  defineProps<{
    group: string
    namespace: string
    scope: DeclarativeI18nScope
    hint: DeclarativeHint
    value: unknown
    options: Required<DeclarativeOption>[]
    loading?: boolean
    disabled?: boolean
    error?: string
    tableCell?: boolean
    hideLabel?: boolean
    retry?: () => void
    inlineAction?: {
      group: string
      hint: DeclarativeHint
      loading: boolean
      run: () => void
    }
  }>(),
  { error: undefined, retry: undefined, inlineAction: undefined }
)
const emit = defineEmits<{
  'update:value': [value: unknown]
  optionsOpen: []
  action: []
  blur: []
  commit: []
}>()
const { t, te, locale } = useI18n()
const panelRegistry = inject(PANEL_REGISTRY_KEY, null)
const panelContext = inject(PANEL_CONTEXT_KEY, null)
const customWidget = computed(() => {
  if (!props.hint.widget || !panelRegistry || !panelContext) return undefined
  return panelRegistry.resolveControl(props.hint.widget)
})
const i18n = computed(() =>
  createDeclarativeI18n(t, te, locale.value, props.namespace, props.scope)
)
// 字段和行内动作分别使用所属分组的翻译，缺失时展示声明字段名。
function fieldLabel(group: string, hint: DeclarativeHint) {
  return i18n.value.config(`${group}.${hint.field}.label`) ?? hint.field ?? ''
}
const label = computed(() => fieldLabel(props.group, props.hint))
const tip = computed(() => i18n.value.tip(props.group, props.hint))
const warning = computed(() => i18n.value.config(`${props.group}.${props.hint.field}.warning`))
const stepper = computed(() => {
  if (props.tableCell || props.hint.component !== 'number') return undefined
  const path = `${props.group}.${props.hint.field}`
  const unit = i18n.value.config(`${path}.unit`)
  const value = props.value
  if (typeof value !== 'number') return { unit }
  const labelPath = `${path}.valueLabels.${value}`
  return {
    unit,
    // 旧版 zeroLabel 即将移除，仅在零值没有新词条时兼容读取。
    valueLabel: i18n.value.config(value === 0 ? [labelPath, `${path}.zeroLabel`] : labelPath),
  }
})
const isAction = computed(() =>
  /* 判断当前控件是否为按钮类动作，以区分触发操作和普通编辑。 */ ['button'].includes(
    props.hint.component || ''
  )
)
const update = (value: unknown) =>
  /* 按控件语义发送动作事件或字段值变更事件，由上层决定执行或保存。 */ isAction.value
    ? emit('action')
    : emit('update:value', value)
const pick = async () => {
  // 按路径类型打开文件或目录选择器，将选中路径提交给表单，并展示选择失败原因。
  try {
    const extensions = props.hint.path_extensions
    const filters = pathFilters(label.value, extensions)
    const selected =
      props.hint.path_kind === 'folder'
        ? await window.electronAPI.selectFolder()
        : (await window.electronAPI.selectFile(filters))?.[0]
    if (selected) {
      emit('update:value', selected)
      emit('commit')
    }
  } catch (error) {
    message.error(apiErrorMessage(error, t('core.emulator.toast.filePickerUnavailable')))
  }
}
</script>

<template>
  <div
    class="declarative-field"
    :aria-label="label"
    :title="tableCell ? tip || undefined : undefined"
  >
    <FieldLabelWithHint v-if="!tableCell && !hideLabel" :text="label" :hint="tip" variant="form" />
    <div class="declarative-field-body" :class="{ 'with-action': inlineAction }">
      <component
        :is="customWidget"
        v-if="customWidget && panelContext && hint.field"
        :panel="panelContext"
        :group="group"
        :field="hint.field"
        :disabled="disabled || hint.editable === false || loading"
      />
      <DeclarativeControl
        v-else
        :compact="tableCell"
        :component="hint.component"
        :label="label"
        :model-value="value"
        :disabled="disabled || hint.editable === false || loading"
        :loading="loading"
        :secret="hint.secret"
        :masked="hint.masked"
        :format="hint.format"
        :widget="hint.widget"
        :ordered="hint.ordered"
        :path-kind="hint.path_kind"
        :min="hint.min"
        :max="hint.max"
        :precision="hint.precision"
        :step="hint.step"
        :unit="stepper?.unit"
        :value-label="stepper?.valueLabel"
        :multiple="hint.multiple"
        :options="options"
        @update:model-value="update"
        @options-open="emit('optionsOpen')"
        @pick="pick"
        @blur="emit('blur')"
        @commit="emit('commit')"
      />
      <DeclarativeControl
        v-if="inlineAction"
        :compact="tableCell"
        :component="inlineAction.hint.component"
        :label="fieldLabel(inlineAction.group, inlineAction.hint)"
        :loading="inlineAction.loading"
        :disabled="disabled || inlineAction.loading || inlineAction.hint.editable !== true"
        @update:model-value="inlineAction.run"
      />
    </div>
    <p v-if="error" class="field-error" role="alert">{{ error }}</p>
    <p v-else-if="warning" class="field-error">{{ warning }}</p>
    <a-button v-if="retry" size="small" type="link" :loading="loading" @click="retry">
      {{ t('core.common.retry') }}
    </a-button>
  </div>
</template>

<style scoped>
.declarative-field,
.declarative-field-body {
  display: grid;
  align-content: start;
  gap: 8px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.declarative-field > :is(.field-error, .ant-btn) {
  grid-column: 1 / -1;
}
.declarative-field > .ant-btn {
  justify-self: start;
}
.declarative-field-body.with-action {
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
}
.field-error {
  margin: 0;
  color: var(--ant-color-error);
  font-size: 12px;
  line-height: 20px;
}
</style>
