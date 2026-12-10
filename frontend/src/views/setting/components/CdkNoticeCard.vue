<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BellOutlined } from '@ant-design/icons-vue'
import type { GlobalConfig } from '@/api'
import type { SettingChangeHandler } from '../settingTypes'
import { useSettingsApi } from '@/composables/useSettingsApi'

/**
 * CDK 到期提醒卡片。
 *
 * 提醒本身走 MAS 已经启用的通知渠道（Server 酱 / QQ / webhook 等），
 * 这里只负责开关和阈值：到点由后端在主界面连上时查一次，一天最多提醒一条。
 */
const props = defineProps<{
  settings: GlobalConfig
  handleSettingChange: SettingChangeHandler
  /** inline = 直接铺开表单（工具页用），否则是通知渠道卡片 + 弹窗 */
  inline?: boolean
}>()

const { t } = useI18n()
const { queryMirrorCdk } = useSettingsApi()

const update = computed(() => props.settings.Update)
const open = ref(false)

const noticeOn = computed({
  get: () => Boolean(update.value?.CdkBannerNotice),
  set: (value: boolean) => void props.handleSettingChange('Update', 'CdkBannerNotice', value),
})

const days = computed({
  get: () => update.value?.CdkBannerDays ?? 30,
  set: (value: number | null) =>
    void props.handleSettingChange('Update', 'CdkBannerDays', clampDays(value)),
})

const enabled = computed(() => noticeOn.value)


/** 天数收敛到 0-365。 */
const clampDays = (value: number | null) => Math.min(365, Math.max(0, Number(value ?? 0)))

/** 卡片上直接显示当前 CDK 还剩多少天，不用点按钮。 */
const remaining = ref<number | null>(null)
const queryRemaining = async () => {
  const cdk = (update.value?.MirrorChyanCDK ?? '').trim()
  if (!cdk) {
    remaining.value = null
    return
  }
  const state = await queryMirrorCdk(cdk)
  remaining.value =
    state?.status === 'ok' && state.expiredTime
      ? Math.floor((state.expiredTime * 1000 - Date.now()) / 86_400_000)
      : null
}

onMounted(queryRemaining)
</script>

<template>
  <div v-if="inline" class="cdk-inline">
    <div class="cdk-form">
      <section class="cdk-group">
        <header class="cdk-group-head">
          <span class="cdk-group-title">{{ t('core.setting.others.cdkNoticeBannerSwitch') }}</span>
          <a-switch v-model:checked="noticeOn" size="small" />
        </header>
        <div v-if="remaining !== null" class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeRemaining') }}</span>
          <span class="cdk-value">{{ t('core.setting.others.cdkNoticeRemainingValue', { days: remaining }) }}</span>
        </div>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeDays') }}</span>
          <a-input-number v-model:value="days" size="small" :min="0" :max="365" class="cdk-number" />
        </div>

        <p class="cdk-hint">{{ t('core.setting.others.cdkNoticeChannelHint') }}</p>
      </section>
    </div>
  </div>

  <template v-else>
    <button type="button" class="chan-card" @click="open = true">
      <div class="chan-card-top">
        <span class="chan-icon" style="--c: #ff7875; color: #ff7875">
          <BellOutlined />
        </span>
        <span class="chan-name">{{ t('core.setting.others.cdkNoticeTitle') }}</span>
        <span class="state" :class="{ idle: !enabled }">
          <i class="dot" :class="{ off: !enabled }" />
          {{ enabled ? t('core.setting.notify.stateEnabled') : t('core.setting.notify.stateDisabled') }}
        </span>
      </div>
      <div class="chan-description">{{ t('core.setting.others.cdkNoticeDesc') }}</div>
      <div v-if="remaining !== null" class="chan-summary">
        {{ t('core.setting.others.cdkNoticeRemaining', { days: remaining }) }}
      </div>
      <div class="chan-hint">{{ t('core.setting.notify.configure') }} ›</div>
    </button>

    <a-modal
      v-model:open="open"
      :title="t('core.setting.others.cdkNoticeTitle')"
      :footer="null"
      width="420px"
    >
      <div class="cdk-form">
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeDays') }}</span>
          <a-input-number v-model:value="days" size="small" :min="0" :max="365" class="cdk-number" />
        </div>
        <p class="cdk-hint">{{ t('core.setting.others.cdkNoticeChannelHint') }}</p>
      </div>
    </a-modal>
  </template>
</template>

<style scoped src="./notifyChannel.css"></style>

<style scoped>
.chan-card {
  text-align: left;
  border: 1px solid var(--ant-color-border-secondary);
  background: var(--ant-color-bg-container);
  border-radius: var(--ant-border-radius-lg);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 148px;
  cursor: pointer;
  color: inherit;
  font: inherit;
  transition:
    border-color 0.16s ease,
    box-shadow 0.16s ease;
}

.chan-card:hover {
  border-color: var(--ant-color-primary);
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.12);
}

.chan-card-top {
  display: flex;
  align-items: center;
  gap: 8px;
}

.chan-icon {
  display: inline-flex;
  font-size: 16px;
}

.chan-name {
  flex: 1;
  font-size: 14px;
  font-weight: 600;
}

.state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--ant-color-success);
}

.state.idle {
  color: var(--ant-color-text-tertiary);
}

.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentcolor;
}

.chan-description {
  font-size: 12px;
  line-height: 1.5;
  color: var(--ant-color-text-secondary);
}

.chan-hint {
  margin-top: auto;
  font-size: 12px;
  color: var(--ant-color-text-tertiary);
}

.cdk-form {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding-top: 4px;
}

.cdk-group {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 24px 28px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 8px;
}

.cdk-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.cdk-group-title {
  font-size: 18px;
  font-weight: 600;
}

.cdk-row {
  display: grid;
  grid-template-columns: 1fr auto;
  min-height: 44px;
  align-items: center;
}

.cdk-row > :last-child {
  justify-self: end;
}

.cdk-label {
  font-size: 16px;
  color: var(--ant-color-text);
}

.cdk-value {
  font-size: 16px;
  color: var(--ant-color-text-secondary);
}

.cdk-hint {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  color: var(--ant-color-text-tertiary);
}

.cdk-number {
  width: 110px;
}

.cdk-inline {
  width: 100%;
}

.cdk-inline :deep(.ant-input-number) {
  width: 150px;
  height: 34px;
}

.cdk-inline :deep(.ant-input-number .ant-input-number-input) {
  height: 32px;
  padding: 0;
  line-height: 32px;
  font-size: 15px;
  text-align: center;
}
</style>
