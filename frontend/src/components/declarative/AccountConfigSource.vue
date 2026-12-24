<script setup lang="ts">
import { computed } from 'vue'
import { SectionCard } from '@/components/ui'
import ConfigPageActions from './ConfigPageActions.vue'
import { useI18n } from 'vue-i18n'
import type {
  DeclarativeHint,
  DeclarativeOption,
  DeclarativeOptions,
} from '@/shared/composables/useDeclarativeOptions'
import GeneralConfigModeSelector from '@/components/blocks/internal/GeneralConfigModeSelector.vue'
import { overlayValues, sourceCards } from '@/components/blocks/internal/configSourceFields'
const props = defineProps<{
  variant: 'plain' | 'card'
  hints: DeclarativeHint[]
  values: Record<string, unknown>
  optionsFor: (hint: DeclarativeHint) => DeclarativeOption[]
  stateFor: DeclarativeOptions['stateFor']
  disabled?: boolean
  errors: Record<string, string>
}>()
const emit = defineEmits<{ change: [field: string, value: unknown] }>()
const { t } = useI18n()
const field = (name: string) => props.hints.find(hint => hint.field === name)
const baseHint = computed(() => field('mode'))
const overlayHint = computed(() => field('if_quick_config'))
const optionStates = computed(() =>
  [baseHint.value, overlayHint.value].flatMap(hint => {
    if (!hint) return []
    const state = props.stateFor('info', hint)
    return state && (state.loading.value || state.error.value)
      ? [{ field: hint.field, ...state }]
      : []
  })
)
const sources = computed(() =>
  sourceCards(baseHint.value, baseHint.value ? props.optionsFor(baseHint.value) : [], t)
)
const overlays = computed(() =>
  overlayValues(overlayHint.value, overlayHint.value ? props.optionsFor(overlayHint.value) : [])
)
const quickConfig = computed(() =>
  overlayHint.value && typeof props.values.if_quick_config === 'boolean'
    ? props.values.if_quick_config
    : undefined
)
function change(field: string, value: unknown) {
  const hint = props.hints.find(hint => hint.field === field)
  if (props.disabled || hint?.editable === false) return
  emit('change', field, value)
}
</script>

<template>
  <SectionCard
    v-if="sources.length || overlays.length || optionStates.length"
    :variant="variant"
    :title="t('core.edit.configurationSource')"
  >
    <template #actions>
      <ConfigPageActions position="@config_source" :disabled="disabled" />
    </template>
    <a-form layout="vertical" class="account-config-source">
      <GeneralConfigModeSelector
        :model-value="String(values.mode ?? '')"
        :options="sources"
        :quick-config="quickConfig"
        :quick-config-options="overlays"
        :quick-config-readonly="overlayHint?.editable === false"
        :disabled="disabled"
        :show-gui-hint="false"
        :alert-message="''"
        @change="change('mode', $event)"
        @quick-config-change="change('if_quick_config', $event)"
      />
      <div v-for="state in optionStates" :key="state.field" role="status">
        <a-spin v-if="state.loading.value" size="small" />
        <p v-if="state.error.value" class="field-error">{{ state.error.value }}</p>
        <a-button
          v-if="state.error.value"
          type="link"
          :loading="state.loading.value"
          @click="state.execute()"
          >{{ t('core.common.retry') }}</a-button
        >
      </div>
      <p
        v-for="name in ['mode', 'if_quick_config'].filter(name => errors[`info.${name}`])"
        :key="name"
        class="field-error"
        role="alert"
      >
        {{ errors[`info.${name}`] }}
      </p>
    </a-form>
  </SectionCard>
</template>

<style scoped>
.account-config-source {
  min-width: 0;
}
.field-error {
  color: var(--ant-color-error);
}
</style>
