<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import PreviewTraySetting from './PreviewTraySetting.vue'
import SettingRow from '@/shared/ui/SettingRow.vue'
import { getConfig, saveConfig } from '@/core/config/config'
import { useDesktopSessionState } from './useDesktopSessionState'
import type { DesktopSessionRequest } from '../../../electron/services/desktopSessionProtocol'

const props = defineProps<{
  active: boolean
  suppressStartupApps: boolean
  saveStartupPreference: (value: boolean) => Promise<boolean>
}>()

const { t } = useI18n()
const text = (key: string) => t(`bootstrap.desktopSession.${key}`)

const { supported, enabled, status, existing, openLabel, pending, locked, toggle, logout, open } =
  useDesktopSessionState(() => props.active)
const resolution = ref<DesktopSessionRequest['resolution']>('1080p')

const savingStartup = ref(false)
async function changeStartupPreference(value: boolean | string | number) {
  savingStartup.value = true
  try {
    await props.saveStartupPreference(value === true)
  } finally {
    savingStartup.value = false
  }
}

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

    <PreviewTraySetting />

    <SettingRow
      class="startup-switch"
      :label="text('suppressStartupApps')"
      :description="text('suppressStartupAppsHint')"
    >
      <a-switch
        :checked="suppressStartupApps"
        :aria-label="text('suppressStartupApps')"
        :loading="savingStartup"
        @change="changeStartupPreference"
      />
    </SettingRow>
    <a-alert
      v-if="suppressStartupApps"
      class="startup-notice"
      type="info"
      show-icon
      :message="text('suppressStartupAppsRecovery')"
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
        :disabled="locked || savingStartup"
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

.startup-switch.ui-row {
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 20px;
}

.startup-switch :deep(.ui-row-description),
.startup-notice.ant-alert {
  font-size: 13px;
  line-height: 21px;
}

.startup-switch.ui-row:has(+ .startup-notice) {
  border: none;
  padding-bottom: 10px;
}

.startup-notice :deep(.ant-alert-icon) {
  align-self: flex-start;
  margin-top: 4px;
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
