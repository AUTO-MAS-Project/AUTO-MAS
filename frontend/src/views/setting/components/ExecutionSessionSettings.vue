<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { BlockOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import type { GlobalConfig } from '@/api'
import { AppModal, SectionCard, SettingRow } from '@/components/ui'
import { isRemoteWeb } from '@/shared/utils/environment'
import DesktopSessionSettings from '../../desktopSession/DesktopSessionSettings.vue'
import RdpStatusSettings from '../../desktopSession/RdpStatusSettings.vue'
import LocalRdpSettings from '../../localRdp/LocalRdpSettings.vue'
import type { LocalRdpMode } from '../../../../electron/services/localRdpProtocol'
import type { SettingGroupChangeHandler } from '@/types/settings'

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
const segmentedKey = ref(0)
const pending = ref<{ expectedMode: LocalRdpMode; mode: LocalRdpMode }>()
const checking = ref(false)
const submitting = ref(false)
const errorCode = ref('')
const childConfirm = ref(false)
const localPane = ref<InstanceType<typeof LocalRdpSettings>>()
const canClean = computed(
  () =>
    errorCode.value === 'session_mode_enabled' &&
    (pending.value?.expectedMode === 'desktop-session' ||
      (pending.value?.expectedMode === 'local-rdp' && localPane.value?.canUninstall === true))
)
const cleanupLabel = computed(() =>
  text(pending.value?.expectedMode === 'desktop-session' ? 'disableChild' : 'uninstall')
)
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

function codeOf(error: unknown) {
  return String(error).match(/([a-z][a-z0-9_]+)$/)?.[1] || 'unknown'
}
const reason = computed(() =>
  !errorCode.value
    ? ''
    : te(`bootstrap.localRdp.errors.${errorCode.value}`)
      ? text(`errors.${errorCode.value}`)
      : text('switchFailed')
)
async function choose(value: unknown) {
  if (!invoke || !supported.value || !mode.value || modal.value || value === mode.value) return
  if (value !== 'desktop-session' && value !== 'local-rdp') return
  const version = ++generation
  pending.value = { expectedMode: mode.value, mode: value }
  errorCode.value = ''
  modal.value = true
  checking.value = true
  try {
    await invoke('mode', { ...pending.value, checkOnly: true })
  } catch (error) {
    if (version === generation) errorCode.value = codeOf(error)
  } finally {
    if (version === generation) checking.value = false
  }
}
async function submit(cleanup = false) {
  const request = pending.value
  if (!invoke || !modal.value || !request || checking.value || submitting.value) return
  if (cleanup ? !canClean.value : Boolean(errorCode.value)) return
  submitting.value = true
  const version = generation
  try {
    if (cleanup) {
      const removed =
        request.expectedMode === 'desktop-session'
          ? (await invoke('disableChildForSwitch', { expectedMode: 'desktop-session' }))
              .disabled === true
          : await localPane.value?.openSwitchUninstall()
      if (version !== generation || !removed) {
        if (version === generation && request.expectedMode === 'desktop-session')
          errorCode.value = 'child_disable_unverified'
        return
      }
      // 只有卸载成功且当前模式仍是刚确认的旧模式时，才准许写入偏好。
      await invoke('mode', { ...request, checkOnly: true })
      if (version !== generation) return
    }
    const result = await invoke('mode', { ...request, checkOnly: false })
    if (version !== generation) return
    mode.value = result.mode
    modal.value = false
  } catch (error) {
    if (version === generation) errorCode.value = codeOf(error)
  } finally {
    childConfirm.value = false
    submitting.value = false
  }
}
function advance() {
  if (checking.value || submitting.value) return
  if (!canClean.value) return void submit()
  if (pending.value?.expectedMode === 'desktop-session') childConfirm.value = true
  else void submit(true) // 本地多用户沿用面板原有的卸载确认框。
}
watch(modal, open => {
  if (!open) {
    // 取消或切换失败时 mode 不变，重建控件以复位原生 radio 的勾选状态。
    segmentedKey.value++
    ++generation
    childConfirm.value = false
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
        :key="segmentedKey"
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
      <RdpStatusSettings v-if="!isRemoteWeb" :active="active && !modal" />
    </template>
    <LocalRdpSettings v-else-if="mode === 'local-rdp'" ref="localPane" :active="active" />
    <AppModal
      v-model:open="modal"
      :title="text('switchTitle')"
      :footer="reason && !canClean ? 'close' : 'confirm'"
      :ok-text="canClean ? cleanupLabel : undefined"
      :ok-disabled="checking"
      :submitting="submitting"
      @ok="advance"
    >
      <p>{{ text('switchNotice') }}</p>
      <a-alert v-if="reason" type="warning" show-icon :message="reason" />
    </AppModal>
    <AppModal
      v-model:open="childConfirm"
      layer="nested"
      :title="text('disableChildTitle')"
      :ok-text="text('disableChild')"
      :ok-danger="true"
      :submitting="submitting"
      @ok="submit(true)"
    >
      <p>{{ text('disableChildNotice') }}</p>
      <p>{{ text('switchNotice') }}</p>
    </AppModal>
  </SectionCard>
</template>
