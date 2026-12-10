<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BellOutlined } from '@ant-design/icons-vue'
import { message } from 'ant-design-vue'
import { OpenAPI } from '@/api'
import type { GlobalConfig } from '@/api'
import type { SettingChangeHandler } from '../settingTypes'
import { useSettingsApi } from '@/composables/useSettingsApi'

/**
 * CDK 到期提醒卡片。
 *
 * 外观与通知渠道卡片一致（标题、状态点、说明、点击配置），点开后在弹窗里分两组
 * 配置：窗口内通知与桌面常驻窗口各有自己的天数与颜色，位置只属于桌面窗口。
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

const bannerOn = computed({
  get: () => Boolean(update.value?.CdkBannerNotice),
  set: (value: boolean) => void props.handleSettingChange('Update', 'CdkBannerNotice', value),
})

const bannerDays = computed({
  get: () => update.value?.CdkBannerDays ?? 30,
  set: (value: number | null) =>
    void props.handleSettingChange('Update', 'CdkBannerDays', clampDays(value)),
})

const bannerSeconds = computed({
  get: () => update.value?.CdkBannerSeconds ?? -1,
  set: (value: number | null) =>
    void props.handleSettingChange('Update', 'CdkBannerSeconds', clampSeconds(value)),
})

const bannerColor = computed({
  get: () => update.value?.CdkBannerColor ?? '#FF6060',
  set: (value: string) => void props.handleSettingChange('Update', 'CdkBannerColor', safeColor(value)),
})

const desktopOn = computed({
  get: () => Boolean(update.value?.CdkDesktopNotice),
  set: (value: boolean) => {
    void props.handleSettingChange('Update', 'CdkDesktopNotice', value).then(syncDesktopNotice)
  },
})

const desktopDays = computed({
  get: () => update.value?.CdkDesktopDays ?? 30,
  set: (value: number | null) =>
    void props.handleSettingChange('Update', 'CdkDesktopDays', clampDays(value)),
})

const desktopSeconds = computed({
  get: () => update.value?.CdkDesktopSeconds ?? -1,
  set: (value: number | null) =>
    void props.handleSettingChange('Update', 'CdkDesktopSeconds', clampSeconds(value)),
})

const desktopColor = computed({
  get: () => update.value?.CdkDesktopColor ?? '#FF6060',
  set: (value: string) => void props.handleSettingChange('Update', 'CdkDesktopColor', safeColor(value)),
})

const desktopPosition = computed({
  get: () => update.value?.CdkDesktopPosition ?? 'top_right',
  set: (value: 'top_right' | 'top_left' | 'bottom_right' | 'bottom_left') =>
    void props.handleSettingChange('Update', 'CdkDesktopPosition', value),
})

const positionOptions = computed(() => [
  { value: 'top_right', label: t('core.setting.others.cdkNoticeTopRight') },
  { value: 'top_left', label: t('core.setting.others.cdkNoticeTopLeft') },
  { value: 'bottom_right', label: t('core.setting.others.cdkNoticeBottomRight') },
  { value: 'bottom_left', label: t('core.setting.others.cdkNoticeBottomLeft') },
])

const desktopLocked = computed(() => update.value?.CdkDesktopLocked ?? true)
const setLocked = (value: boolean) =>
  void props.handleSettingChange('Update', 'CdkDesktopLocked', value)

/** 点「保存」：锁住位置，先收掉预览，再按设置同步正式提醒。 */
const saveDesktop = async () => {
  await props.handleSettingChange('Update', 'CdkDesktopLocked', true)
  await fetch(`${OpenAPI.BASE}/api/setting/mirror-cdk/notice/close`, { method: 'POST' }).catch(
    () => null
  )
  await syncDesktopNotice()
}

/** 点「修改」：先解锁再弹一个可拖动的窗口，用户拖到合适位置后点「保存」。 */
const editDesktop = async () => {
  await props.handleSettingChange('Update', 'CdkDesktopLocked', false)
  await testDesktop()
}

const enabled = computed(() => bannerOn.value || desktopOn.value)

/** 停留秒数收敛到 0-300，0 表示不自动消失。 */
// -1 表示一直显示，所以下限是 -1
const clampSeconds = (value: number | null) => Math.min(300, Math.max(-1, Number(value ?? -1)))

/** 天数收敛到 0-365。 */
const clampDays = (value: number | null) => Math.min(365, Math.max(0, Number(value ?? 0)))

/** 只接受 #RRGGBB，其他输入丢弃，避免把半截颜色写进配置。 */
const safeColor = (value: string) => {
  const text = (value || '').trim()
  if (!/^#[0-9a-fA-F]{6}$/.test(text)) return '#FF6060'
  return text.toUpperCase()
}

/** 没填 CDK 就不用弹测试了，直接提示去配。 */
const cdkReady = (): boolean => {
  const cdk = (update.value?.MirrorChyanCDK ?? '').trim()
  if (cdk) return true
  message.warning(t('core.setting.others.cdkNoticeNoCdk'), 4.5)
  return false
}
/** 让后端按当前设置维护桌面提醒：该显示就显示，该收掉就收掉。 */
const syncDesktopNotice = async () => {
  await fetch(`${OpenAPI.BASE}/api/setting/mirror-cdk/notice/sync`, { method: 'POST' }).catch(
    () => null
  )
}
/** 测试窗口内提示。 */
const testingBanner = ref(false)
const testBanner = () => {
  if (!cdkReady()) return
  testingBanner.value = true
  message.warning(t('core.setting.others.cdkNoticeBanner', { days: bannerDays.value }), 4.5)
  testingBanner.value = false
}

/** 测试桌面窗口。 */
const testingDesktop = ref(false)
const testDesktop = async () => {
  if (!cdkReady()) return
  testingDesktop.value = true
  try {
    await fetch(`${OpenAPI.BASE}/api/setting/mirror-cdk/notice`, { method: 'POST' }).catch(
      () => null
    )
  } finally {
    testingDesktop.value = false
  }
}
/** 卡片上直接显示当前 CDK 还剩多少天，不用点按钮。 */
const remaining = ref<number | null>(null)
const queryRemaining = async () => {
  const cdk = (update.value?.MirrorChyanCDK ?? '').trim()
  if (!cdk) {
    remaining.value = null
    return
  }
  const state = await queryMirrorCdk(cdk)
  if (state?.status === 'ok' && state.expiredTime) {
    remaining.value = Math.floor((state.expiredTime * 1000 - Date.now()) / 86_400_000)
  } else {
    remaining.value = null
  }
}

onMounted(queryRemaining)
watch(() => update.value?.MirrorChyanCDK, queryRemaining)
</script>

<template>
  <div v-if="inline" class="cdk-inline">
    <div class="cdk-form">
      <section class="cdk-group">
        <header class="cdk-group-head">
          <span class="cdk-group-title">{{ t('core.setting.others.cdkNoticeBannerSwitch') }}</span>
          <a-switch v-model:checked="bannerOn" size="small" />
        </header>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeDays') }}</span>
          <a-input-number v-model:value="bannerDays" size="small" :min="0" :max="365" class="cdk-number" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label" :title="t('core.setting.others.cdkNoticeSecondsHint')">{{ t('core.setting.others.cdkNoticeSeconds') }}</span>
          <a-input-number v-model:value="bannerSeconds" size="small" :min="-1" :max="300" class="cdk-number" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeColor') }}</span>
          <a-input v-model:value="bannerColor" size="small" class="cdk-color" />
        </div>
        <div class="cdk-group-foot">
          <a-button size="small" type="primary" :loading="testingBanner" @click="testBanner">
            {{ t('core.setting.others.cdkNoticeTest') }}
          </a-button>
        </div>
      </section>

      <section class="cdk-group">
        <header class="cdk-group-head">
          <span class="cdk-group-title">{{ t('core.setting.others.cdkNoticeDesktopSwitch') }}</span>
          <a-switch v-model:checked="desktopOn" size="small" />
        </header>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeDays') }}</span>
          <a-input-number v-model:value="desktopDays" size="small" :min="0" :max="365" class="cdk-number" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label" :title="t('core.setting.others.cdkNoticeSecondsHint')">{{ t('core.setting.others.cdkNoticeSeconds') }}</span>
          <a-input-number v-model:value="desktopSeconds" size="small" :min="-1" :max="300" class="cdk-number" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeColor') }}</span>
          <a-input v-model:value="desktopColor" size="small" class="cdk-color" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticePosition') }}</span>
          <a-select v-model:value="desktopPosition" size="small" :options="positionOptions" class="cdk-select" />
        </div>
        <div class="cdk-group-foot">
          <a-button size="small" :disabled="!desktopLocked" @click="editDesktop">
            {{ t('core.setting.others.cdkNoticeEdit') }}
          </a-button>
          <a-button size="small" :disabled="desktopLocked" @click="saveDesktop">
            {{ t('core.setting.others.cdkNoticeSave') }}
          </a-button>
        </div>
        <div class="cdk-group-foot">
          <a-button size="small" type="primary" :loading="testingDesktop" @click="testDesktop">
            {{ t('core.setting.others.cdkNoticeTest') }}
          </a-button>
        </div>
      </section>
    </div>
  </div>

  <template v-else>  <button type="button" class="chan-card" @click="open = true">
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
    width="460px"
  >
    <div class="cdk-form">
      <section class="cdk-group">
        <header class="cdk-group-head">
          <span class="cdk-group-title">{{ t('core.setting.others.cdkNoticeBannerSwitch') }}</span>
          <a-switch v-model:checked="bannerOn" size="small" />
        </header>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeDays') }}</span>
          <a-input-number v-model:value="bannerDays" size="small" :min="0" :max="365" class="cdk-number" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label" :title="t('core.setting.others.cdkNoticeSecondsHint')">{{ t('core.setting.others.cdkNoticeSeconds') }}</span>
          <a-input-number v-model:value="bannerSeconds" size="small" :min="-1" :max="300" class="cdk-number" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeColor') }}</span>
          <a-input v-model:value="bannerColor" size="small" class="cdk-color" />
        </div>
        <div class="cdk-group-foot">
          <a-button size="small" type="primary" :loading="testingBanner" @click="testBanner">
            {{ t('core.setting.others.cdkNoticeTest') }}
          </a-button>
        </div>
      </section>

      <section class="cdk-group">
        <header class="cdk-group-head">
          <span class="cdk-group-title">{{ t('core.setting.others.cdkNoticeDesktopSwitch') }}</span>
          <a-switch v-model:checked="desktopOn" size="small" />
        </header>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeDays') }}</span>
          <a-input-number v-model:value="desktopDays" size="small" :min="0" :max="365" class="cdk-number" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label" :title="t('core.setting.others.cdkNoticeSecondsHint')">{{ t('core.setting.others.cdkNoticeSeconds') }}</span>
          <a-input-number v-model:value="desktopSeconds" size="small" :min="-1" :max="300" class="cdk-number" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticeColor') }}</span>
          <a-input v-model:value="desktopColor" size="small" class="cdk-color" />
        </div>
        <div class="cdk-row">
          <span class="cdk-label">{{ t('core.setting.others.cdkNoticePosition') }}</span>
          <a-select
            v-model:value="desktopPosition"
            size="small"
            :options="positionOptions"
            class="cdk-select"
          />
        </div>
        <div class="cdk-group-foot">
          <a-button size="small" :disabled="!desktopLocked" @click="editDesktop">
            {{ t('core.setting.others.cdkNoticeEdit') }}
          </a-button>
          <a-button size="small" :disabled="desktopLocked" @click="saveDesktop">
            {{ t('core.setting.others.cdkNoticeSave') }}
          </a-button>
        </div>
        <div class="cdk-group-foot">
          <a-button size="small" type="primary" :loading="testingDesktop" @click="testDesktop">
            {{ t('core.setting.others.cdkNoticeTest') }}
          </a-button>
        </div>
      </section>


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
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 8px;
}

.cdk-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.cdk-group-title {
  font-size: 13px;
  font-weight: 600;
}

.cdk-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.cdk-label {
  font-size: 13px;
  color: var(--ant-color-text-secondary);
}

.cdk-number {
  width: 96px;
}

.cdk-color {
  width: 110px;
}

.cdk-select {
  width: 110px;
}

.cdk-group-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}


/* 工具页里空间大，字号和控件都放大一号 */
.cdk-inline {
  width: 100%;
  max-width: 100%;
}

.cdk-inline .cdk-form {
  gap: 24px;
}

.cdk-inline .cdk-group {
  gap: 20px;
  padding: 28px 32px;
}

.cdk-inline .cdk-group-title {
  font-size: 18px;
}

.cdk-inline .cdk-label {
  font-size: 16px;
  color: var(--ant-color-text);
}

.cdk-inline .cdk-row {
  display: grid;
  grid-template-columns: 1fr auto;
  min-height: 44px;
  padding: 4px 0;
  align-items: center;
}

.cdk-inline .cdk-row > :last-child {
  /* 和下方「发送测试通知」按钮右对齐，形成一条竖线 */
  justify-self: end;
}

.cdk-inline .cdk-label {
  display: inline-flex;
  align-items: center;
  min-height: 40px;
  line-height: 1.4;
}

.cdk-inline :deep(.ant-input),
.cdk-inline :deep(.ant-input-number),
.cdk-inline :deep(.ant-select-selector) {
  height: 40px;
  font-size: 16px;
}

.cdk-inline :deep(.ant-input-number) {
  width: 150px;
  height: 34px;
}

.cdk-inline :deep(.ant-select) {
  width: 260px;
}

.cdk-inline :deep(.ant-btn) {
  height: 40px;
  padding: 0 24px;
  font-size: 16px;
}

/* 输入框里的数字与文字居中显示 */
.cdk-inline :deep(.ant-input-number-input),
.cdk-inline :deep(.ant-input) {
  text-align: center;
}
/* 数字输入框内部的文字垂直居中（默认会偏上） */
.cdk-inline :deep(.ant-input-number .ant-input-number-input) {
  height: 32px;
  padding: 0;
  line-height: 32px;
  font-size: 15px;
  text-align: center;
}
</style>
