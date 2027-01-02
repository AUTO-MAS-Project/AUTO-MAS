<script setup lang="ts">
import { isRemoteWeb } from '@/core/runtime/environment'
import { useI18n } from 'vue-i18n'
import { computed, ref, watch } from 'vue'
import { ControlOutlined } from '@ant-design/icons-vue'
import type { GlobalConfig } from '@/api'
import type { SettingChangeHandler } from '@/core/config/settings'
import { useNavigateTo } from '@/core/navigation/navigateTo'
import SectionCard from '@/shared/ui/SectionCard.vue'
import SettingRow from '@/shared/ui/SettingRow.vue'
import VoiceSettings from './components/VoiceSettings.vue'
import ExecutionSessionSettings from './components/ExecutionSessionSettings.vue'

const navigateTo = useNavigateTo()

const { t } = useI18n()
const taskPreventsIdleSleep = window.electronAPI?.isMacOS === true

const { settings, handleSettingChange } = defineProps<{
  active: boolean
  settings: GlobalConfig
  handleSettingChange: SettingChangeHandler
}>()

type HistoryRetentionTime = NonNullable<
  NonNullable<GlobalConfig['Function']>['HistoryRetentionTime']
>
const historyRetentionOptions = computed<{ label: string; value: HistoryRetentionTime }[]>(() => [
  { label: t('core.setting.retention.d7'), value: 7 },
  { label: t('core.setting.retention.d15'), value: 15 },
  { label: t('core.setting.retention.d30'), value: 30 },
  { label: t('core.setting.retention.d60'), value: 60 },
  { label: t('core.setting.retention.d90'), value: 90 },
  { label: t('core.setting.retention.d180'), value: 180 },
  { label: t('core.setting.retention.d365'), value: 365 },
  { label: t('core.setting.retention.forever'), value: 0 },
])

const handleHistoryRetentionChange = (value: unknown) => {
  const option = historyRetentionOptions.value.find(option => option.value === value)
  if (option) void handleSettingChange('Function', 'HistoryRetentionTime', option.value)
}

const limit = ref<number | null>(null)
const savedLimit = computed(() => settings.History?.VideoStorageLimitMiB ?? 1024)
watch(
  savedLimit,
  value => {
    limit.value = value
  },
  { immediate: true }
)
const canSaveLimit = computed(
  () =>
    limit.value !== null &&
    Number.isInteger(limit.value) &&
    limit.value >= 1 &&
    limit.value <= 1048576 &&
    limit.value !== savedLimit.value
)
const saveLimit = async () => {
  if (canSaveLimit.value && limit.value !== null)
    await handleSettingChange('History', 'VideoStorageLimitMiB', limit.value)
}

const countdownOptions = computed(() =>
  ([0, 5, 10, 15, 30, 60] as const).map(value => ({
    value,
    label: value ? t('core.autoStart.seconds', { count: value }) : t('core.autoStart.off'),
  }))
)
const changeCountdown = (value: unknown) => {
  const option = countdownOptions.value.find(item => item.value === value)
  if (option) void handleSettingChange('Function', 'AutoStartCountdown', option.value)
}

type HistoryOrder = NonNullable<NonNullable<GlobalConfig['Function']>['HistoryOrder']>
const historyOrderOptions = computed<{ label: string; value: HistoryOrder }[]>(() => [
  { label: t('core.setting.func.historyOrderDesc'), value: 'desc' },
  { label: t('core.setting.func.historyOrderAsc'), value: 'asc' },
])

const handleHistoryOrderChange = (value: unknown) => {
  const option = historyOrderOptions.value.find(option => option.value === value)
  if (option) void handleSettingChange('Function', 'HistoryOrder', option.value)
}
</script>
<template>
  <div class="tab-content function-settings">
    <!-- 功能：历史保留时长与条目顺序 + 全局开关，一项一行 -->
    <SectionCard :title="t('core.setting.func.featureSection')" :icon="ControlOutlined">
      <SettingRow
        :label="t('core.setting.func.retention')"
        :hint="t('core.setting.func.retentionTip')"
      >
        <a-select
          :value="settings.Function?.HistoryRetentionTime"
          :options="historyRetentionOptions"
          class="retention-select"
          :aria-label="t('core.setting.func.retention')"
          @change="handleHistoryRetentionChange"
        />
      </SettingRow>

      <SettingRow
        :label="t('core.setting.func.videoLimit')"
        :hint="t('core.setting.func.videoLimitTip')"
      >
        <a-space wrap>
          <a-input-number
            v-model:value="limit"
            :min="1"
            :max="1048576"
            :precision="0"
            :aria-label="t('core.setting.func.videoLimit')"
            addon-after="MiB"
            @press-enter="saveLimit"
          />
          <a-button :disabled="!canSaveLimit" @click="saveLimit">{{
            t('core.setting.tray.save')
          }}</a-button>
        </a-space>
      </SettingRow>

      <SettingRow
        :label="t('core.setting.func.historyOrder')"
        :hint="t('core.setting.func.historyOrderTip')"
      >
        <a-select
          :value="settings.Function?.HistoryOrder ?? 'desc'"
          :options="historyOrderOptions"
          class="retention-select"
          :aria-label="t('core.setting.func.historyOrder')"
          @change="handleHistoryOrderChange"
        />
      </SettingRow>

      <SettingRow :label="t('core.autoStart.setting')" :description="t('core.autoStart.hint')">
        <a-select
          :value="settings.Function?.AutoStartCountdown ?? 0"
          :options="countdownOptions"
          class="retention-select"
          :aria-label="t('core.autoStart.setting')"
          @change="changeCountdown"
        />
      </SettingRow>

      <SettingRow :label="t('core.setting.func.silent')" :hint="t('core.setting.func.silentTip')">
        <a-switch
          :checked="settings.Function?.IfSilence === true"
          :aria-label="t('core.setting.func.silent')"
          @change="
            (checked: boolean | string | number) =>
              handleSettingChange('Function', 'IfSilence', !!checked)
          "
        />
      </SettingRow>

      <SettingRow
        v-if="taskPreventsIdleSleep"
        :label="t('core.setting.func.taskIdleSleep')"
        :description="t('core.setting.func.taskIdleSleepTip')"
      />
      <SettingRow
        v-else
        :label="t('core.setting.func.preventSleep')"
        :hint="t('core.setting.func.preventSleepTip')"
      >
        <a-switch
          :checked="settings.Function?.IfAllowSleep === true"
          :aria-label="t('core.setting.func.preventSleep')"
          @change="
            (checked: boolean | string | number) =>
              handleSettingChange('Function', 'IfAllowSleep', !!checked)
          "
        />
      </SettingRow>

      <SettingRow
        :label="t('core.setting.func.telemetry')"
        :hint="t('core.setting.func.telemetryTip')"
      >
        <a-switch
          :checked="settings.Function?.IfEnableTelemetry !== false"
          :aria-label="t('core.setting.func.telemetry')"
          @change="
            (checked: boolean | string | number) =>
              handleSettingChange('Function', 'IfEnableTelemetry', !!checked)
          "
        />
      </SettingRow>

      <SettingRow
        :label="t('core.setting.func.blockAds')"
        :hint="t('core.setting.func.blockAdsIntro')"
      >
        <a-switch
          :checked="settings.Function?.IfBlockAd === true"
          :aria-label="t('core.setting.func.blockAds')"
          @change="
            (checked: boolean | string | number) =>
              handleSettingChange('Function', 'IfBlockAd', !!checked)
          "
        />
      </SettingRow>
    </SectionCard>

    <ExecutionSessionSettings
      :active="active"
      :suppress-startup-apps="settings.DesktopSession?.SuppressStartupApps === true"
      :save-startup-preference="
        value => handleSettingChange('DesktopSession', 'SuppressStartupApps', value)
      "
    />

    <VoiceSettings :settings="settings.Voice" :handle-setting-change="handleSettingChange" />

    <!-- 个人版编排的「并非神秘入口」已移入神秘入口，这里只留群友的「神秘入口」一个入口 -->
    <!-- 神秘入口读取本机设备指纹，远程网关不转发 /api/mystery -->
    <div v-if="!isRemoteWeb" class="flavor-entries">
      <a-button
        type="text"
        size="small"
        class="mystery-entry"
        @click="navigateTo('/settings/mystery')"
      >
        <span class="mystery-entry-label">{{ t('core.mystery.entry') }}</span>
      </a-button>
    </div>
  </div>
</template>

<style scoped>
.retention-select {
  width: 220px;
}

.flavor-entries {
  display: flex;
  justify-content: flex-end;
}

.flavor-entries :deep(.ant-btn) {
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
}

.mystery-entry {
  opacity: 0;
}

.mystery-entry:hover,
.mystery-entry:focus {
  opacity: 1;
}

.mystery-entry-label {
  background-image: linear-gradient(
    90deg,
    var(--ant-color-primary),
    var(--ant-color-error),
    var(--ant-color-warning),
    var(--ant-color-success),
    var(--ant-color-primary)
  );
  background-size: 200% 100%;
  -webkit-background-clip: text;
  background-clip: text;
  -webkit-text-fill-color: transparent;
  animation: mystery-entry-flow 3s linear infinite paused;
}

.mystery-entry:hover .mystery-entry-label,
.mystery-entry:focus .mystery-entry-label {
  animation-play-state: running;
}

@keyframes mystery-entry-flow {
  to {
    background-position: 200% 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .mystery-entry-label {
    animation: none;
  }
}

@media (forced-colors: active) {
  .mystery-entry-label {
    background: none;
    -webkit-text-fill-color: currentColor;
    animation: none;
  }
}
</style>
