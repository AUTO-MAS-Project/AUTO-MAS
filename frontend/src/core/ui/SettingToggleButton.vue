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
const switchSize = computed(() => (props.size === 'small' ? 'small' : 'default'))

function handleChange(value: boolean | string | number) {
  const next = Boolean(value)
  emit('update:modelValue', next)
  emit('change', next)
}
</script>

<template>
  <a-switch
    class="setting-toggle-button"
    :checked="modelValue"
    :disabled="disabled"
    :loading="loading"
    :size="switchSize"
    :checked-children="t('core.comp.enabled')"
    :un-checked-children="t('core.comp.disabled')"
    @change="handleChange"
  />
</template>
