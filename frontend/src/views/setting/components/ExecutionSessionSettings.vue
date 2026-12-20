<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { BlockOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import type { GlobalConfig } from '@/api'
import { AppModal, SectionCard, SettingRow } from '@/components/ui'
import { isRemoteWeb } from '@/utils/environment'
import DesktopSessionSettings from '../../desktopSession/DesktopSessionSettings.vue'
import RdpStatusSettings from '../../desktopSession/RdpStatusSettings.vue'
import LocalRdpSettings from '../../localRdp/LocalRdpSettings.vue'
import type { LocalRdpMode } from '../../../../electron/services/localRdpProtocol'
import type { SettingGroupChangeHandler } from '../settingTypes'

const props = defineProps<{
  active: boolean
  settings: GlobalConfig
  handleSettingGroupChange: SettingGroupChangeHandler
}>()
const { t, te } = useI18n()
const text = (key: string) => t(`bootstrap.localRdp.${key}`)
const invoke = !isRemoteWeb && window.electronAPI?.localRdp
const mode = ref<LocalRdpMode>()
const supported = ref(false)
const loadFailed = ref(false)
const modal = ref(false)
const pending = ref<{ expectedMode: LocalRdpMode; mode: LocalRdpMode }>()
const checking = ref(false)
const submitting = ref(false)
const reason = ref('')
let generation = 0
const options = computed(() => [
  { value: 'desktop-session', label: text('desktopSession') },
  { value: 'local-rdp', label: text('localRdp') },
])

async function refresh() {
  const version = ++generation
  loadFailed.value = false
  if (!invoke) {
    mode.value = 'desktop-session'
    return
  }
  try {
    const result = await invoke('modeState')
    if (version !== generation) return
    if (!options.value.some(option => option.value === result.mode)) throw new Error()
    mode.value = result.mode
    supported.value = result.supported
  } catch {
    if (version !== generation) return
    mode.value = undefined
    supported.value = false
    loadFailed.value = true
  }
}
watch(
  () => props.active,
  active => {
    if (active) void refresh()
    else {
      ++generation
      modal.value = false
    }
  },
  { immediate: true }
)

function errorMessage(error: unknown) {
  const code = String(error).match(/([a-z][a-z0-9_]+)$/)?.[1]
  return code && te(`bootstrap.localRdp.errors.${code}`)
    ? text(`errors.${code}`)
    : text('switchFailed')
}
async function choose(value: unknown) {
  if (!invoke || !supported.value || !mode.value || modal.value || value === mode.value) return
  if (value !== 'desktop-session' && value !== 'local-rdp') return
  const version = ++generation
  pending.value = { expectedMode: mode.value, mode: value }
  reason.value = ''
  modal.value = true
  checking.value = true
  try {
    await invoke('mode', { ...pending.value, checkOnly: true })
  } catch (error) {
    if (version === generation) reason.value = errorMessage(error)
  } finally {
    if (version === generation) checking.value = false
  }
}
async function commit() {
  if (
    !invoke ||
    !modal.value ||
    !pending.value ||
    checking.value ||
    submitting.value ||
    reason.value
  )
    return
  submitting.value = true
  const version = generation
  try {
    const result = await invoke('mode', { ...pending.value, checkOnly: false })
    if (version !== generation) return
    mode.value = result.mode
    modal.value = false
  } catch (error) {
    if (version === generation) reason.value = errorMessage(error)
  } finally {
    submitting.value = false
  }
}
watch(modal, open => {
  if (!open) {
    ++generation
    pending.value = undefined
    checking.value = false
    if (props.active) void refresh()
  }
})
</script>

<template>
  <SectionCard :title="text('sessionSettings')" :icon="BlockOutlined">
    <SettingRow v-if="invoke" :label="text('mode')">
      <a-segmented
        :value="mode"
        :options="options"
        :disabled="!supported || !mode || modal"
        :aria-label="text('mode')"
        @change="choose"
      />
    </SettingRow>
    <a-alert v-if="loadFailed" type="error" show-icon :message="text('switchStateUnknown')">
      <template #action
        ><a-button size="small" @click="refresh">{{ text('retryRead') }}</a-button></template
      >
    </a-alert>
    <template v-if="mode === 'desktop-session'">
      <DesktopSessionSettings
        :active="active"
        :settings="settings"
        :handle-setting-group-change="handleSettingGroupChange"
      />
      <RdpStatusSettings v-if="!isRemoteWeb" :active="active" />
    </template>
    <LocalRdpSettings v-else-if="mode === 'local-rdp'" :active="active" />
    <AppModal
      v-model:open="modal"
      :title="text('switchTitle')"
      :footer="reason ? 'close' : 'confirm'"
      :ok-disabled="checking"
      :submitting="submitting"
      @ok="commit"
    >
      <p>{{ text('switchNotice') }}</p>
      <a-alert v-if="reason" type="warning" show-icon :message="reason" />
    </AppModal>
  </SectionCard>
</template>
