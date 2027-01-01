<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import SettingRow from '@/shared/ui/SettingRow.vue'
import { getConfig, saveConfig } from '@/core/config/config'
import { useDesktopSessionState } from './useDesktopSessionState'
import type { DesktopSessionRequest } from '../../../electron/services/desktopSessionProtocol'

const props = defineProps<{ active: boolean; suppressStartup?: boolean; suppressShared?: boolean }>()
const emit = defineEmits<{ suppress: [enabled: boolean]; shared: [enabled: boolean] }>()

const { t } = useI18n()
const text = (key: string) => t(`bootstrap.desktopSession.${key}`)

const { supported, enabled, status, existing, openLabel, pending, locked, toggle, logout, open } =
  useDesktopSessionState(() => props.active)
const resolution = ref<DesktopSessionRequest['resolution']>('1080p')

const recovery = ref('')
const notice = ref('')
const recovering = ref(false)
async function readGuard(retry = false) {
  if (recovering.value) return
  recovering.value = true
  try {
    const result = await window.electronAPI?.desktopSessionStartupGuard?.(retry)
    recovery.value = result?.state ?? 'unknown'
    notice.value = result?.notice ?? ''
    if (result?.code === 'child_admin_required') message.error(text('errors.child_admin_required'))
    else if (retry && recovery.value === 'idle') message.success(text('guard.idle'))
  } catch {
    recovery.value = 'unknown'
  } finally {
    recovering.value = false
  }
}
watch(
  () => props.active && supported.value,
  (visible, _, cleanup) => {
    if (!visible) return
    void readGuard()
    const timer = window.setInterval(() => void readGuard(), 5000)
    cleanup(() => window.clearInterval(timer))
  },
  { immediate: true }
)

const clearingCredentials = ref(false)
async function clearCredentials() {
  clearingCredentials.value = true
  try {
    const result = await window.electronAPI?.desktopSessionClearCredentials?.()
    if (!result || result.code) throw new Error()
    if (result.cleared) message.success(text('credentialsCleared'))
    else message.info(text('credentialsEmpty'))
  } catch {
    message.error(text('clearCredentialsFailed'))
  } finally {
    clearingCredentials.value = false
  }
}

function changeResolution(value: unknown) {
  if (value !== '1080p' && value !== '1440p' && value !== 'primary') return
  resolution.value = value
  void saveConfig({ desktopSessionResolution: value }).catch(() => undefined)
}

onMounted(async () => {
  try {
    const config = await getConfig()
    if (
      config.desktopSessionResolution === 'primary' ||
      config.desktopSessionResolution === '1440p'
    )
      resolution.value = config.desktopSessionResolution
  } catch {
    // 读不到偏好时用默认参数。
  }
})
</script>

<template>
  <div>
    <a-alert
      v-if="supported === false"
      type="info"
      show-icon
      class="card-alert"
      :message="text('unsupported')"
    />

    <SettingRow :label="text('resolution')">
      <a-select
        :value="resolution"
        class="row-select"
        :aria-label="text('resolution')"
        :options="[
          { value: '1080p', label: '1920 × 1080' },
          { value: '1440p', label: '2560 × 1440' },
          { value: 'primary', label: text('primaryResolution') },
        ]"
        @change="changeResolution"
      />
    </SettingRow>

    <SettingRow v-if="supported" :label="text('guard.toggle')" :description="text('guard.hint')">
      <a-switch
        :checked="suppressStartup === true"
        :disabled="locked || recovery === 'active'"
        :aria-label="text('guard.toggle')"
        @change="emit('suppress', !!$event)"
      />
    </SettingRow>
    <SettingRow
      v-if="supported && suppressStartup"
      :label="text('guard.shared')"
      :description="text('guard.sharedHint')"
    >
      <a-switch
        :checked="suppressShared === true"
        :disabled="locked || recovery === 'active'"
        :aria-label="text('guard.shared')"
        @change="emit('shared', !!$event)"
      />
    </SettingRow>
    <SettingRow
      v-if="supported && recovery"
      :label="text('guard.recovery')"
      :description="text('guard.' + recovery)"
    >
      <a-button
        v-if="['pending', 'blocked', 'unknown'].includes(recovery)"
        :loading="recovering"
        @click="readGuard(recovery !== 'unknown')"
        >{{ text('guard.retry') }}</a-button
      >
    </SettingRow>
    <a-alert
      v-if="supported && notice"
      show-icon
      type="warning"
      :message="text('guard.' + notice)"
    />

    <SettingRow v-if="supported" class="child-switch" :label="text('childSwitch.' + status)">
      <a-button
        :type="enabled === false ? 'primary' : 'default'"
        :danger="enabled === true"
        :loading="pending === 'toggle'"
        :disabled="locked || (existing && !enabled)"
        @click="toggle"
      >
        {{
          text(
            enabled === undefined
              ? 'childSwitch.retry'
              : enabled
                ? 'childSwitch.disable'
                : 'childSwitch.enable'
          )
        }}
      </a-button>
    </SettingRow>

    <footer class="footer-actions">
      <a-button :disabled="locked" :loading="clearingCredentials" @click="clearCredentials">{{
        text('clearCredentials')
      }}</a-button>
      <a-button
        v-if="existing"
        danger
        :disabled="locked"
        :loading="pending === 'logout'"
        @click="logout"
        >{{ text('closeLogoff') }}</a-button
      >
      <a-button
        v-if="openLabel"
        type="primary"
        :disabled="locked"
        :loading="pending === 'open'"
        @click="open(resolution)"
      >
        {{ text(openLabel) }}
      </a-button>
    </footer>
  </div>
</template>

<style scoped>
.card-alert {
  margin-bottom: 8px;
}

.row-select {
  width: 100%;
}

.child-switch.ui-row {
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
}

.footer-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 16px 0 8px;
}

.footer-actions .ant-btn {
  min-width: 0;
  min-height: var(--ant-control-height, 32px);
  height: auto;
  white-space: normal;
  overflow-wrap: anywhere;
}
</style>
