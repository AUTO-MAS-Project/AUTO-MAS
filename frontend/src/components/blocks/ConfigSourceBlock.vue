<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { SectionCard } from '@/components/ui'
import GeneralConfigModeSelector from '@/components/blocks/internal/GeneralConfigModeSelector.vue'
import ConfigPageActions from '@/components/declarative/ConfigPageActions.vue'
import '@/components/declarative/declarativeTypography.css'
import type { ConfigModeOption } from '@/components/blocks/internal/configModeOptions'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'
import { useDeclarativeOptions } from '@/composables/useDeclarativeOptions'
import { overlayValues, sourceCards } from './internal/configSourceFields'

export type ConfigFieldBinding = { group: string; field: string }

const props = withDefaults(
  defineProps<{
    panel: PluginPanelContext
    baseBinding?: ConfigFieldBinding
    quickConfigBinding?: ConfigFieldBinding
    options?: ConfigModeOption[]
    alertMessage?: string
    showActions?: boolean
    showQuickConfig?: boolean
    quickConfigReadonly?: boolean
    compact?: boolean
    embedded?: boolean
  }>(),
  {
    baseBinding: undefined,
    quickConfigBinding: undefined,
    options: undefined,
    alertMessage: undefined,
    showActions: true,
    showQuickConfig: true,
    quickConfigReadonly: undefined,
    compact: false,
    embedded: false,
  }
)

const { t } = useI18n()
const savingMode = ref(false)
const disabled = computed(() => props.panel.locked.value || props.panel.busy.value)

function resolveGroupValues(group: string): Record<string, unknown> {
  const raw = props.panel.values.value[group] as Record<string, unknown> | undefined
  return raw ?? {}
}

const baseValue = computed(() => {
  const binding = props.baseBinding
  if (!binding) return ''
  const groupValues = resolveGroupValues(binding.group)
  const raw = groupValues[binding.field]
  return raw == null ? '' : String(raw)
})

const options = useDeclarativeOptions(
  computed(() => ({
    ...props.panel.values.value,
    uid: props.panel.target.configUid,
    pluginName: props.panel.mount.pluginName,
    ui: {
      hints: Object.fromEntries(
        props.panel.groups.value.map(group => [
          group.name,
          group.hints.filter(hint =>
            [props.baseBinding, props.showQuickConfig ? props.quickConfigBinding : undefined].some(
              binding => binding?.group === group.name && binding.field === hint.field
            )
          ),
        ])
      ),
    },
  }))
)
function fieldHint(binding?: ConfigFieldBinding) {
  return (
    binding &&
    props.panel.groups.value
      .find(group => group.name === binding.group)
      ?.hints.find(hint => hint.field === binding.field)
  )
}
const baseHint = computed(() => fieldHint(props.baseBinding))
const quickHint = computed(() =>
  props.showQuickConfig ? fieldHint(props.quickConfigBinding) : undefined
)
const optionStates = computed(() =>
  [props.baseBinding, props.showQuickConfig ? props.quickConfigBinding : undefined].flatMap(
    binding => {
      const hint = fieldHint(binding)
      if (!binding || !hint) return []
      const state = options.stateFor(binding.group, hint)
      return state && (state.loading.value || state.error.value)
        ? [{ key: `${binding.group}.${binding.field}`, ...state }]
        : []
    }
  )
)
const quickOptions = computed(() =>
  overlayValues(
    quickHint.value,
    quickHint.value ? options.optionsFor(props.quickConfigBinding!.group, quickHint.value) : []
  )
)

const quickConfigValue = computed<boolean | undefined>(() => {
  if (!quickHint.value || !quickOptions.value.length) return undefined
  const binding = props.quickConfigBinding
  if (!binding) return undefined
  const value = resolveGroupValues(binding.group)[binding.field]
  return typeof value === 'boolean' ? value : undefined
})

const modeOptions = computed(() =>
  sourceCards(
    baseHint.value,
    baseHint.value ? options.optionsFor(props.baseBinding!.group, baseHint.value) : [],
    t,
    props.options
  )
)
async function handleBaseChange(value: boolean | string) {
  const binding = props.baseBinding
  if (!binding) return
  if (!modeOptions.value.some(option => option.value === value && !option.disabled)) return
  if (savingMode.value || disabled.value) return
  savingMode.value = true
  try {
    await props.panel.saveConfig(
      [{ group: binding.group, field: binding.field, value }],
      props.panel.editPhase ?? 'commit'
    )
  } finally {
    savingMode.value = false
  }
}

async function handleQuickConfigChange(value: boolean) {
  const binding = props.quickConfigBinding
  if (!binding || !props.showQuickConfig) return
  if (quickHint.value?.editable === false || !quickOptions.value.includes(value)) return
  if (savingMode.value || disabled.value) return
  savingMode.value = true
  try {
    await props.panel.saveConfig(
      [{ group: binding.group, field: binding.field, value }],
      props.panel.editPhase ?? 'commit'
    )
  } finally {
    savingMode.value = false
  }
}
</script>

<template>
  <template v-if="embedded && (modeOptions.length || quickOptions.length)">
    <GeneralConfigModeSelector
      :model-value="baseValue"
      :options="modeOptions"
      :disabled="disabled"
      :saving="savingMode"
      :quick-config="quickConfigValue"
      :quick-config-options="quickOptions"
      :quick-config-disabled="disabled || savingMode"
      :quick-config-readonly="quickConfigReadonly || quickHint?.editable === false"
      :compact="compact"
      :alert-message="alertMessage ?? t('core.edit.configSourceHintBase')"
      :show-gui-hint="!showActions"
      @change="handleBaseChange"
      @quick-config-change="handleQuickConfigChange"
    />
  </template>
  <SectionCard
    v-else-if="!embedded && (modeOptions.length || quickOptions.length)"
    class="config-info-section"
    variant="plain"
    :title="t('core.edit.configurationSource')"
  >
    <template v-if="showActions" #actions>
      <ConfigPageActions position="@config_source" :disabled="disabled || savingMode" />
    </template>
    <a-form layout="vertical" class="config-source-block-form">
      <GeneralConfigModeSelector
        :model-value="baseValue"
        :options="modeOptions"
        :disabled="disabled"
        :saving="savingMode"
        :quick-config="quickConfigValue"
        :quick-config-options="quickOptions"
        :quick-config-disabled="disabled || savingMode"
        :quick-config-readonly="quickConfigReadonly || quickHint?.editable === false"
        :compact="compact"
        :alert-message="alertMessage ?? t('core.edit.configSourceHintBase')"
        :show-gui-hint="!showActions"
        @change="handleBaseChange"
        @quick-config-change="handleQuickConfigChange"
      />
    </a-form>
  </SectionCard>
  <div v-for="state in optionStates" :key="state.key" role="status">
    <a-spin v-if="state.loading.value" size="small" />
    <a-alert v-if="state.error.value" type="error" show-icon :message="state.error.value">
      <template #action
        ><a-button :loading="state.loading.value" @click="state.execute()">{{
          t('core.common.retry')
        }}</a-button></template
      >
    </a-alert>
  </div>
</template>
