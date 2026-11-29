<script setup lang="ts">
import { OptionCapsule } from '@/components/ui'
import { useI18n } from 'vue-i18n'

withDefaults(
  defineProps<{
    disabled?: boolean
    size?: 'large' | 'middle'
  }>(),
  { disabled: false, size: 'large' }
)
const mode = defineModel<'full' | 'incremental'>({ required: true })
const emit = defineEmits<{ change: [value: 'full' | 'incremental'] }>()
const { t } = useI18n()
</script>

<template>
  <a-form-item :label="t('core.edit.updatePackageMode')">
    <OptionCapsule
      v-model:value="mode"
      :aria-label="t('core.edit.updatePackageMode')"
      :disabled="disabled"
      :options="[
        { label: t('core.edit.updatePackageFull'), value: 'full' },
        { label: t('core.edit.updatePackageIncremental'), value: 'incremental' },
      ]"
      @change="emit('change', $event as 'full' | 'incremental')"
      block
    />
  </a-form-item>
</template>
