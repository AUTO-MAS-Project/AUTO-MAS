<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

const props = withDefaults(
  defineProps<{
    modelValue?: boolean
    disabled?: boolean
    loading?: boolean
    size?: 'small' | 'middle' | 'large'
  }>(),
  { modelValue: false, disabled: false, loading: false, size: 'large' }
)

const emit = defineEmits<{ 'update:modelValue': [value: boolean]; change: [value: boolean] }>()
const { t } = useI18n()
const label = computed(() => t(props.modelValue ? 'core.comp.enabled' : 'core.comp.disabled'))
const toggle = () => {
  if (props.disabled || props.loading) return
  const value = !props.modelValue
  emit('update:modelValue', value)
  emit('change', value)
}
</script>

<template>
  <a-button
    class="setting-toggle-button"
    :class="{ 'setting-toggle-button--on': modelValue }"
    :disabled="disabled"
    :loading="loading"
    :size="size"
    :aria-pressed="modelValue"
    @click="toggle"
  >
    {{ label }}
  </a-button>
</template>

<style scoped>
.setting-toggle-button {
  --toggle-off-bg: var(--ant-color-fill-secondary);
  --toggle-on-bg: var(--ant-color-primary-bg);
  --toggle-on-text: var(--ant-color-primary);

  min-width: 60px;
  border-radius: 6px;
  border-color: var(--ant-color-border);
  color: var(--ant-color-text-secondary);
  background: var(--toggle-off-bg);
  font-weight: var(--config-control-font-weight, 600);
}

html.appearance-ptilopsis .setting-toggle-button {
  --toggle-off-bg: var(--ant-color-bg-container);
  --toggle-on-bg: var(--ant-color-primary);
  --toggle-on-text: var(--app-on-primary);
}

.setting-toggle-button.ant-btn-lg {
  min-width: 88px;
}

.setting-toggle-button.ant-btn:not(.setting-toggle-button--on):not(:disabled):is(
    :hover,
    :focus-visible
  ) {
  border-color: var(--ant-color-border);
  color: var(--ant-color-text-secondary);
  background: var(--toggle-off-bg);
}

.setting-toggle-button--on,
.setting-toggle-button.ant-btn.setting-toggle-button--on:not(:disabled):is(:hover, :focus-visible) {
  border-color: var(--ant-color-primary);
  color: var(--toggle-on-text);
  background: var(--toggle-on-bg);
}

.setting-toggle-button.ant-btn:disabled {
  border-color: var(--ant-color-border);
  color: var(--ant-color-text-secondary);
  background: var(--ant-color-bg-container-disabled);
  opacity: 1;
}
</style>
