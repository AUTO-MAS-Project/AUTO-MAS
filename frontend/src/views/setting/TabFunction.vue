<script setup lang="ts">
import { isRemoteWeb } from '@/utils/environment'
import { useI18n } from 'vue-i18n'
import { computed, ref } from 'vue'
import { ControlOutlined, QuestionCircleOutlined } from '@ant-design/icons-vue'
import type { GlobalConfig } from '@/api'
import type { SettingChangeHandler, SettingGroupChangeHandler } from './settingTypes'
import { navigateTo } from '@/router'
import AppModal from '@/components/ui/AppModal.vue'
import SectionCard from '@/components/ui/SectionCard.vue'
import SettingRow from '@/components/ui/SettingRow.vue'
import VoiceSettings from './components/VoiceSettings.vue'
import DesktopSessionSettings from '../desktopSession/DesktopSessionSettings.vue'

const { t } = useI18n()
const telemetryDetailOpen = ref(false)
// 词条按「发送内容 / 启动诊断 / 去向 / 留存与关闭 / 本机数据」分段，逐段渲染成独立段落，
// 屏幕阅读器会在段落间停顿，比单个 pre-line 段落更好读。
const telemetryDetailSections = computed(() =>
  t('core.setting.func.telemetryTip')
    .split('\n')
    .map(section => section.trim())
    .filter(Boolean)
)

const { settings, handleSettingChange, handleSettingGroupChange } = defineProps<{
  active: boolean
  settings: GlobalConfig
  handleSettingChange: SettingChangeHandler
  handleSettingGroupChange: SettingGroupChangeHandler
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
        :description="t('core.setting.func.telemetrySummary')"
      >
        <a-button type="link" size="small" @click="telemetryDetailOpen = true">
          {{ t('core.setting.func.telemetryDetails') }}
        </a-button>
        <a-switch
          :checked="settings.Function?.IfEnableTelemetry !== false"
          :aria-label="t('core.setting.func.telemetry')"
          @change="
            (checked: boolean | string | number) =>
              handleSettingChange('Function', 'IfEnableTelemetry', !!checked)
          "
        />
      </SettingRow>

      <!-- 拦广告的支持范围带列表，ⓘ 里放富文本，其余说明仍走 SettingRow 的 hint -->
      <SettingRow>
        <template #label>
          <span class="row-label">
            {{ t('core.setting.func.blockAds') }}
            <a-tooltip :trigger="['hover', 'focus']">
              <template #title>
                <div style="max-width: 300px">
                  <p>{{ t('core.setting.func.blockAdsIntro') }}</p>
                  <ul style="margin: 8px 0; padding-left: 16px">
                    <li>
                      <strong>{{ t('core.emulator.type.mumu') }}</strong
                      >: {{ t('core.setting.func.blockAdsMumu') }}
                    </li>
                    <li>
                      <strong>{{ t('core.emulator.type.ldplayer') }}</strong
                      >: {{ t('core.setting.func.blockAdsLd') }}
                    </li>
                  </ul>
                </div>
              </template>
              <QuestionCircleOutlined
                class="help-icon"
                tabindex="0"
                :aria-label="t('core.setting.func.blockAds')"
              />
            </a-tooltip>
          </span>
        </template>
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

    <!-- 双列时卡片按序号轮流放左右列：分身排第二张独占右列（清单会变长），功能与语音提示在左列 -->
    <DesktopSessionSettings
      :active="active"
      :settings="settings"
      :handle-setting-group-change="handleSettingGroupChange"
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

    <AppModal
      v-model:open="telemetryDetailOpen"
      size="md"
      :title="t('core.setting.func.telemetry')"
      footer="close"
    >
      <p v-for="section in telemetryDetailSections" :key="section" class="telemetry-detail-text">
        {{ section }}
      </p>
    </AppModal>
  </div>
</template>

<style scoped>
.retention-select {
  width: 220px;
}

/* 每节一段，段间留 10px 呼吸；单段内不再需要 pre-line */
.telemetry-detail-text {
  margin: 0 0 10px;
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  line-height: 22px;
}

.telemetry-detail-text:last-child {
  margin-bottom: 0;
}

/* 行标签沿用 SettingRow 的 form 级排版，供富文本 ⓘ 的行使用 */
.row-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--ant-color-text);
  font-size: 14px;
  font-weight: 600;
}

.help-icon:focus-visible {
  border-radius: 3px;
  outline: 2px solid var(--ant-color-primary);
  outline-offset: 2px;
}

.help-icon {
  flex: 0 0 auto;
  color: var(--ant-color-text-tertiary);
  font-size: 14px;
  cursor: help;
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
