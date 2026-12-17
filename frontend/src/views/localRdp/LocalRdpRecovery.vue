<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { AppModal } from '@/components/ui'
import type { LocalRdpDetection } from '../../../electron/services/localRdpProtocol'

const props = defineProps<{ detection?: LocalRdpDetection; disabled: boolean }>()
const emit = defineEmits<{ updated: [LocalRdpDetection]; refresh: [] }>()
const { t } = useI18n()
const key = 'bootstrap.localRdp.recovery'
const recovery = computed(() => props.detection?.pendingRecovery)
const pending = computed(() => (recovery.value?.state === 'manual_review' ? null : recovery.value))
const external = computed(
  () => props.detection?.externallyManaged || props.detection?.recoveryOwnership === 'external'
)
const unavailable = computed(() => {
  if (external.value) return 'external'
  if (!props.detection) return 'checkRequired'
  if (recovery.value?.state === 'manual_review') return 'manual'
  if (!pending.value) return 'noRecord'
  if (!['auto-mas', 'windows'].includes(props.detection.recoveryOwnership ?? ''))
    return 'ownershipUnverified'
  if (props.disabled) return 'busy'
  return null
})
const eligible = computed(() => (unavailable.value ? undefined : pending.value?.transactionId))
const confirmed = ref<string>()
const busy = ref(false)
const open = computed(() => confirmed.value !== undefined)

function close() {
  if (!busy.value) confirmed.value = undefined
}

watch(eligible, transactionId => {
  if (confirmed.value !== transactionId) close()
})

function requestRecovery() {
  if (!busy.value && eligible.value) confirmed.value = eligible.value
}

async function recover() {
  const invoke = window.electronAPI?.localRdp
  const transactionId = confirmed.value
  if (!invoke || busy.value || !transactionId || eligible.value !== transactionId) return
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
  <a-alert
    :type="recovery ? 'warning' : 'info'"
    show-icon
    class="card-alert"
    :message="t(`${key}.${recovery ? 'title' : 'restoreTitle'}`)"
  >
    <template #description>
      <template v-if="pending">
        <p>{{ t(`${key}.transaction`, { id: pending.transactionId }) }}</p>
        <ul v-if="Object.keys(pending.steps).length">
          <li v-for="(step, name) in pending.steps" :key="name">
            {{ t(`${key}.step.${step.status}`, { name, detail: step.error ?? '' }) }}
          </li>
        </ul>
      </template>
      <p v-if="unavailable">{{ t(`${key}.${unavailable}`) }}</p>
      <a-button :disabled="!eligible" :loading="busy" @click="requestRecovery">
        {{ t(`${key}.${pending && !external ? 'action' : 'restoreAction'}`) }}
      </a-button>
    </template>
  </a-alert>
  <AppModal
    :open="open"
    :title="t(`${key}.title`)"
    :ok-text="t(`${key}.action`)"
    :submitting="busy"
    :ok-disabled="!eligible"
    @ok="recover"
    @cancel="close"
  >
    <p>{{ t(`${key}.confirm`) }}</p>
  </AppModal>
</template>
