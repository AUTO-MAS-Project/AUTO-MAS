<script setup lang="ts">
import { onMounted } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { useSettingsApi } from '@/composables/useSettingsApi'
import { OpenAPI } from '@/api'

/**
 * CDK 到期提醒。
 *
 * 借应用里报错提示那套外观（ant-design-vue 通知），不另画横幅：
 * 打开开关、CDK 剩余天数低于阈值时弹一条，`duration: 0` 让用户自己关掉。
 */
const DAY_MS = 86_400_000
const NOTICE_KEY = 'cdk-expiry-notice'

const { t } = useI18n()
const { getSettings, queryMirrorCdk } = useSettingsApi()

onMounted(async () => {
  const settings = await getSettings()
  const update = settings?.Update

  // 桌面窗口由后端按设置维护：启动时同步一次，开关生效不再依赖是否打开过工具页
  await fetch(`${OpenAPI.BASE}/api/setting/mirror-cdk/notice/sync`, { method: 'POST' }).catch(
    () => null
  )

  if (!update?.CdkBannerNotice) return

  const cdk = (update.MirrorChyanCDK ?? '').trim()
  if (!cdk) return

  const state = await queryMirrorCdk(cdk)
  if (state?.status !== 'ok' || !state.expiredTime) return

  // 与设置页的提示同口径：按整天向下取整
  const remaining = Math.floor((state.expiredTime * 1000 - Date.now()) / DAY_MS)
  if (remaining > (update.CdkBannerDays ?? 30)) return

  // 和每日签到同一套顶部提示，不用报错那种卡片式通知
  message.warning(
    t('core.setting.others.cdkNoticeBanner', { days: remaining }),
    update.CdkBannerSeconds ?? 0
  )
})
</script>

<template>
  <!-- 只负责弹提示，不渲染 DOM -->
</template>
