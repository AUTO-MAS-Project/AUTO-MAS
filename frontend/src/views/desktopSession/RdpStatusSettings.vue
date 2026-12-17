<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingRow from '@/components/ui/SettingRow.vue'
import type { DesktopRdpStatus } from '../../../electron/services/desktopSessionProtocol'

const props = defineProps<{ active: boolean }>()
const { t } = useI18n()
const supported = ref(false)
const checking = ref(false)
const failed = ref(false)
const status = ref<DesktopRdpStatus>()
const text = (key: string) => t(`bootstrap.desktopSession.rdpStatus.${key}`)

const restoreHint = computed(() => {
  if (!status.value) return 'checkRequired'
  if (status.value.ownership === 'external') return 'managedElsewhere'
  if (status.value.ownership === 'unknown') return 'ownershipUnverified'
  return 'readOnly'
})

async function refresh() {
  const read = window.electronAPI?.desktopReadRdpStatus
  if (!read || checking.value) return
  checking.value = true
  try {
    status.value = await read()
    failed.value = false
  } catch {
    status.value = undefined
    failed.value = true
  } finally {
    checking.value = false
  }
}

watch(
  () => props.active,
  async active => {
    const api = window.electronAPI
    if (!active || !api?.desktopReadRdpStatus || !api.desktopSessionSupported) return
    supported.value = await api.desktopSessionSupported().catch(() => false)
    if (supported.value && props.active) await refresh()
  },
  { immediate: true }
)
</script>

<template>
  <SettingRow v-if="supported" stacked :label="text('title')" :hint="text('description')">
    <a-space wrap>
      <template v-if="status">
        <a-tag :color="status.ownership === 'external' ? 'green' : 'default'">
          {{ text(`owner.${status.ownership}`) }}
        </a-tag>
        <a-tag>{{ text(`service.${status.service}`) }}</a-tag>
        <a-tag>{{ text(`listener.${status.listener}`) }}</a-tag>
      </template>
      <a-button :loading="checking" @click="refresh">{{ text('check') }}</a-button>
      <a-button :disabled="true" aria-describedby="rdp-restore-unavailable">{{
        text('restore')
      }}</a-button>
    </a-space>
    <p v-if="failed" role="status">{{ text('failed') }}</p>
    <p id="rdp-restore-unavailable">
      {{ text(restoreHint) }}
    </p>
  </SettingRow>
</template>
