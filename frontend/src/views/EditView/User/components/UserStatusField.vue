<template>
  <a-form-item>
    <template #label>
      <FieldLabelWithHint :text="t('core.edit.enabled')" :hint="hint" variant="form" />
    </template>
    <a-switch
      :checked="value"
      :disabled="disabled"
      :aria-label="t('core.edit.enabled')"
      :checked-children="t('core.edit.yes')"
      :un-checked-children="t('core.edit.no')"
      @change="handleChange($event === true)"
    />
  </a-form-item>
</template>
<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import FieldLabelWithHint from '@/components/FieldLabelWithHint.vue'
defineProps<{ hint?: string; placeholder?: string; disabled?: boolean }>()
const value = defineModel<boolean>({ required: true })
const emit = defineEmits<{ save: [value: boolean] }>()

const { t } = useI18n()

const handleChange = (enabled: boolean) => {
  value.value = enabled
  emit('save', enabled)
}
</script>
