<template>
  <a-modal
    :open="!!hint"
    :title="t('core.edit.mfwHintTitle')"
    :mask-closable="!converting"
    :closable="!converting"
    @cancel="emit('close')"
  >
    <template v-if="hint">
      <p>{{ body }}</p>
      <a class="mfw-hint-doc" :href="docUrl" @click.prevent="openDoc">
        {{ t('core.edit.mfwHintDocLink') }}
        <ExportOutlined />
      </a>
      <div v-if="hint.canConvert" class="mfw-hint-delete">
        <a-checkbox v-model:checked="deleteOriginal" :disabled="converting">
          {{ t('core.edit.mfwHintDeleteOriginal') }}
        </a-checkbox>
      </div>
    </template>
    <template #footer>
      <template v-if="hint?.canConvert">
        <a-button :disabled="converting" @click="emit('close')">
          {{ t('core.edit.mfwHintKeep') }}
        </a-button>
        <a-button type="primary" :loading="converting" @click="emit('convert', deleteOriginal)">
          {{ t('core.edit.mfwHintConvert') }}
        </a-button>
      </template>
      <a-button v-else type="primary" @click="emit('close')">
        {{ t('core.edit.mfwHintGotIt') }}
      </a-button>
    </template>
  </a-modal>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ExportOutlined } from '@ant-design/icons-vue'
import { useLocale } from '@/composables/useLocale'
import { MAS_DOC_URLS, localizeDocUrl, openHelpLink } from '@/utils/openExternal'
import type { MfwProjectHint } from '../composables/useMfwProjectHint'

const props = defineProps<{ hint: MfwProjectHint | null; converting: boolean }>()
const emit = defineEmits<{ close: []; convert: [deleteOriginal: boolean] }>()

const { t } = useI18n()
const { locale } = useLocale()
const deleteOriginal = ref(false)
watch(
  () => props.hint,
  () => (deleteOriginal.value = false)
)

const body = computed(() => {
  const hint = props.hint
  if (!hint?.canConvert) return t('core.edit.mfwHintNoMfwBody')
  if (!hint.name) return t('core.edit.mfwHintConvertBody')
  const project = hint.version ? `${hint.name} ${hint.version}` : hint.name
  return t('core.edit.mfwHintConvertBodyNamed', { project })
})
const docUrl = computed(() => localizeDocUrl(MAS_DOC_URLS.maafw, locale.value))
const openDoc = () => openHelpLink(docUrl.value, 'docs', 'script')
</script>

<style scoped>
.mfw-hint-doc {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.mfw-hint-delete {
  margin-top: 16px;
}
</style>
