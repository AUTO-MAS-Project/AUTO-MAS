<script setup lang="ts">
import { computed, ref } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { AppModal } from '@/components/ui'
import type {
  LocalRdpDetection,
  LocalRdpRecovery,
} from '../../../electron/services/localRdpProtocol'

const props = defineProps<{ recovery: LocalRdpRecovery; disabled: boolean }>()
const emit = defineEmits<{ updated: [LocalRdpDetection]; refresh: [] }>()
const { t } = useI18n()
const key = 'bootstrap.localRdp.recovery'
const pending = computed(() => (props.recovery.state === 'manual_review' ? null : props.recovery))
const confirmed = ref<string>()
const busy = ref(false)
const open = computed(() => confirmed.value !== undefined)

function close() {
  if (!busy.value) confirmed.value = undefined
}

async function recover() {
  const invoke = window.electronAPI?.localRdp
  const transactionId = confirmed.value
  if (
    !invoke ||
    busy.value ||
    props.disabled ||
    !transactionId ||
    pending.value?.transactionId !== transactionId
  )
    return
  busy.value = true
  try {
    const outcome = await invoke('recover', { transactionId })
    emit('updated', outcome.detection)
    if (outcome.state === 'rolled_back') message.success(t(`${key}.restored`))
    else message.warning(t(`${key}.remaining`))
  } catch (error) {
    const detail = (error instanceof Error ? error.message : String(error))
      .replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/, '')
      .trim()
    const translated = `${key}.errors.${detail}`
    message.error(t(translated) === translated ? t(`${key}.failed`) : t(translated))
    emit('refresh')
  } finally {
    busy.value = false
    close()
  }
}
</script>

<template>
  <a-alert type="warning" show-icon class="card-alert" :message="t(`${key}.title`)">
    <template #description>
      <template v-if="pending">
        <p>{{ t(`${key}.transaction`, { id: pending.transactionId }) }}</p>
        <ul v-if="Object.keys(pending.steps).length">
          <li v-for="(step, name) in pending.steps" :key="name">
            {{ t(`${key}.step.${step.status}`, { name, detail: step.error ?? '' }) }}
          </li>
        </ul>
        <a-button :disabled="disabled" :loading="busy" @click="confirmed = pending.transactionId">
          {{ t(`${key}.action`) }}
        </a-button>
      </template>
      <span v-else>{{ t(`${key}.manual`) }}</span>
    </template>
  </a-alert>
  <AppModal
    :open="open"
    :title="t(`${key}.title`)"
    :ok-text="t(`${key}.action`)"
    :submitting="busy"
    :ok-disabled="disabled"
    @ok="recover"
    @cancel="close"
  >
    <p>{{ t(`${key}.confirm`) }}</p>
  </AppModal>
</template>
