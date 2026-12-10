<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { useSettingsApi } from '@/composables/useSettingsApi'
import type { GlobalConfig } from '@/api'
import CdkNoticeCard from '@/views/setting/components/CdkNoticeCard.vue'

/**
 * 工具页里的 CDK 到期提醒入口。
 *
 * 卡片本身是通知设置页那张，这里只负责把全局设置读进来并写回去，
 * 让它在工具页也能独立使用。
 */
const { t } = useI18n()
const { getSettings, updateSettings } = useSettingsApi()
const settings = ref<GlobalConfig | null>(null)
const saving = ref(false)

onMounted(async () => {
  settings.value = await getSettings()
})

/**
 * 只提交改动的这一个字段。
 *
 * 设置页就是这么存的：整份回写会把别处刚改的值写回旧快照。
 */
const handleSettingChange = async (
  category: keyof GlobalConfig,
  key: string,
  value: unknown
): Promise<boolean> => {
  if (!settings.value) return false
  const group = settings.value[category] as Record<string, unknown> | undefined
  if (!group) return false
  saving.value = true
  try {
    const ok = await updateSettings({ [category]: { [key]: value } } as GlobalConfig)
    if (!ok) {
      message.error(t('core.apiErrors.requestFailed'))
      return false
    }
    group[key] = value
    return true
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="cdk-tool">
    <a-spin :spinning="saving">
      <CdkNoticeCard
        v-if="settings"
        inline
        :settings="settings"
        :handle-setting-change="handleSettingChange"
      />
    </a-spin>
  </div>
</template>

<style scoped>
.cdk-tool {
  padding: 24px 32px;
}
</style>
