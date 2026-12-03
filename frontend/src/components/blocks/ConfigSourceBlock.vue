<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { SectionCard } from '@/components/ui'
import GeneralConfigModeSelector from '@/views/EditView/User/GeneralConfigModeSelector.vue'
import ConfigActionsSection from '@/views/EditView/User/ConfigActionsSection.vue'
import type { ConfigModeOption } from '@/views/EditView/User/configModeOptions'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

export type ConfigFieldBinding = { group: string; field: string }

const props = withDefaults(
  defineProps<{
    panel: PluginPanelContext
    baseBinding?: ConfigFieldBinding
    quickConfigBinding?: ConfigFieldBinding
    options?: ConfigModeOption[]
    alertMessage?: string
    showImport?: boolean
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
    showImport: false,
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
  return raw === undefined || raw === null || raw === '' ? 'shared' : String(raw)
})

const hasQuickConfig = computed(() => {
  if (!props.showQuickConfig) return false
  const binding = props.quickConfigBinding
  if (!binding) return false
  const groupValues = resolveGroupValues(binding.group)
  if (binding.field in groupValues) return true
  const group = props.panel.groups.value.find(item => item.name === binding.group)
  return Boolean(group?.hints.some(hint => hint.field === binding.field))
})

const quickConfigValue = computed<boolean | undefined>(() => {
  if (!hasQuickConfig.value) return undefined
  const binding = props.quickConfigBinding
  if (!binding) return undefined
  return Boolean(resolveGroupValues(binding.group)[binding.field])
})

const defaultThreeStateOptions = computed<ConfigModeOption[]>(() => [
  {
    value: 'shared',
    title: t('core.edit.script'),
    description: t('core.edit.useScriptS'),
    icon: 'database',
  },
  {
    value: 'independent',
    title: t('core.edit.user'),
    description: t('core.edit.useThisUserS'),
    icon: 'database',
  },
  {
    value: 'native',
    title: t('core.edit.directControl'),
    description: t('core.edit.useScriptSCurrent'),
    icon: 'setting',
  },
])

const modeOptions = computed(() => props.options ?? defaultThreeStateOptions.value)
const scriptLabel = computed(() => props.panel.scriptType.value || props.panel.mount.pluginName)

async function handleBaseChange(value: boolean | string) {
  const binding = props.baseBinding
  if (!binding) return
  if (savingMode.value || disabled.value) return
  savingMode.value = true
  try {
    await props.panel.saveConfig([{ group: binding.group, field: binding.field, value }], 'commit')
  } finally {
    savingMode.value = false
  }
}

async function handleQuickConfigChange(value: boolean) {
  const binding = props.quickConfigBinding
  if (!binding || !props.showQuickConfig) return
  if (savingMode.value || disabled.value) return
  savingMode.value = true
  try {
    await props.panel.saveConfig([{ group: binding.group, field: binding.field, value }], 'commit')
  } finally {
    savingMode.value = false
  }
}
</script>

<template>
  <template v-if="embedded">
    <GeneralConfigModeSelector
      :model-value="baseValue"
      :options="modeOptions"
      :disabled="disabled"
      :saving="savingMode"
      :quick-config="quickConfigValue"
      :quick-config-disabled="disabled || savingMode"
      :quick-config-readonly="quickConfigReadonly"
      :compact="compact"
      :alert-message="alertMessage ?? t('core.edit.configSourceHintBase')"
      :show-gui-hint="!showActions"
      @change="handleBaseChange"
      @quick-config-change="handleQuickConfigChange"
    />
    <ConfigActionsSection
      v-if="showActions"
      :base="baseValue"
      :script-label="scriptLabel"
      :disabled="disabled || panel.nativeSessionActive.value"
      :config-loading="panel.nativeSessionLoading.value"
      :configuring="panel.nativeSessionActive.value"
      :show-import="showImport"
      @configure="panel.startNativeSession()"
      @script-config="panel.openScriptSettings()"
    />
  </template>
  <SectionCard v-else variant="plain" :title="t('core.edit.configurationSource')">
    <a-form layout="vertical" class="config-source-block-form">
      <GeneralConfigModeSelector
        :model-value="baseValue"
        :options="modeOptions"
        :disabled="disabled"
        :saving="savingMode"
        :quick-config="quickConfigValue"
        :quick-config-disabled="disabled || savingMode"
        :quick-config-readonly="quickConfigReadonly"
        :compact="compact"
        :alert-message="alertMessage ?? t('core.edit.configSourceHintBase')"
        :show-gui-hint="!showActions"
        @change="handleBaseChange"
        @quick-config-change="handleQuickConfigChange"
      />
      <ConfigActionsSection
        v-if="showActions"
        :base="baseValue"
        :script-label="scriptLabel"
        :disabled="disabled || panel.nativeSessionActive.value"
        :config-loading="panel.nativeSessionLoading.value"
        :configuring="panel.nativeSessionActive.value"
        :show-import="showImport"
        @configure="panel.startNativeSession()"
        @script-config="panel.openScriptSettings()"
      />
    </a-form>
  </SectionCard>
</template>
