<script setup lang="ts">
import { ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { LinkOutlined } from '@ant-design/icons-vue'
import { AppModal } from '@/shared/ui'
import { openExternalUrl } from '@/core/runtime/openExternal'
import { localRdpErrorText } from './localRdpErrorText'
import type { LocalRdpDetection } from '../../../../electron/services/localRdpProtocol'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  saved: [detection: LocalRdpDetection]
}>()

const { t } = useI18n()
const text = (key: string) => t(`bootstrap.localRdp.${key}`)
const content = ref('')
const saving = ref(false)
const error = ref('')

watch(
  () => props.open,
  open => {
    if (open) error.value = ''
  }
)

function openSource() {
  void openExternalUrl('https://github.com/stascorp/rdpwrap/issues')
}

async function save() {
  const invoke = window.electronAPI?.localRdp
  const raw = content.value
  if (!invoke || !raw.trim() || saving.value) return
  saving.value = true
  error.value = ''
  try {
    const detection = await invoke('saveIni', { content: raw })
    emit('saved', detection)
    emit('update:open', false)
    content.value = ''
    message.success(text('iniSucceeded'))
  } catch (err) {
    error.value = localRdpErrorText(err, text('iniFailed'), t)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AppModal
    :open="open"
    size="lg"
    :title="text('iniTitle')"
    :ok-text="saving ? text('iniSaving') : text('iniSave')"
    :submitting="saving"
    :ok-disabled="!content.trim() || saving"
    @update:open="emit('update:open', $event)"
    @ok="save"
  >
    <template #header>
      <div class="ini-modal-header">
        <span class="ini-modal-title">{{ text('iniTitle') }}</span>
        <a-button size="small" :disabled="saving" @click="openSource">
          <template #icon><LinkOutlined /></template>
          {{ text('getIni') }}
        </a-button>
      </div>
    </template>
    <p class="form-detail">{{ text('iniHint') }}</p>
    <a-textarea
      v-model:value="content"
      class="ini-input"
      :rows="12"
      :disabled="saving"
      :placeholder="text('iniPlaceholder')"
      spellcheck="false"
    />
    <a-alert v-if="error" type="error" show-icon class="ini-alert" :message="error" />
  </AppModal>
</template>

<style scoped src="./localRdpSettings.css"></style>
