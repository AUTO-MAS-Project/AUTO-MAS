<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { UI_MASKED_VALUE } from '@/utils/fieldPatch'

const props = defineProps<{ value: string; placeholder?: string; disabled?: boolean }>()
const emit = defineEmits<{ 'update:value': [value: string]; commit: [value: string] }>()
const { t } = useI18n()
const draft = ref(props.value)
const masked = computed(() => draft.value === UI_MASKED_VALUE)
let edited = false
let replacingMasked = false

watch(
  () => props.value,
  value => {
    if (value === draft.value) return
    draft.value = value
    edited = false
  }
)

function edit(value: string) {
  if (props.disabled || value === UI_MASKED_VALUE) return
  if (!edited) replacingMasked = masked.value
  draft.value = value
  edited = true
  if (!replacingMasked) emit('update:value', value)
}

function commit() {
  if (!edited || masked.value || props.disabled) return
  edited = false
  if (replacingMasked) {
    // 留空保留已存凭据；只有「清空」才提交空值。
    if (draft.value === '') {
      draft.value = UI_MASKED_VALUE
      return
    }
    emit('update:value', draft.value)
  }
  emit('commit', draft.value)
}

function clear() {
  if (props.disabled) return
  draft.value = ''
  edited = false
  emit('update:value', '')
  emit('commit', '')
}
</script>

<template>
  <a-input-password
    :value="masked ? '' : draft"
    :placeholder="masked ? t('core.plugins.maskedPlaceholder') : placeholder"
    :disabled="disabled"
    @update:value="edit"
    @blur="commit"
  >
    <template v-if="masked" #addonAfter>
      <a-button type="link" size="small" :disabled="disabled" @click="clear">
        {{ t('core.edit.clear') }}
      </a-button>
    </template>
  </a-input-password>
</template>
