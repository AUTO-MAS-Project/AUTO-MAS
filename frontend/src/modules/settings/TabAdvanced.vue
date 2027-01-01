<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { CloudDownloadOutlined, CodeOutlined } from '@ant-design/icons-vue'
import { message } from 'ant-design-vue'
import { ref } from 'vue'
import { useLogExport } from '@/core/logs/useLogExport'
import SectionCard from '@/shared/ui/SectionCard.vue'
import SettingRow from '@/shared/ui/SettingRow.vue'
import UpgradeBackupSettings from './components/UpgradeBackupSettings.vue'
import { isRemoteWeb } from '@/core/runtime/environment'
const { t } = useI18n()

const { openDevTools } = defineProps<{
  openDevTools: () => void
}>()

const logger = window.electronAPI.getLogger('日志管理')
const { exportingLogs, packageLogs: exportLogsZip } = useLogExport()
const exportingDataBackup = ref(false)

const exportDataBackup = async () => {
  exportingDataBackup.value = true
  try {
    const result = await window.electronAPI?.exportDataBackup?.()
    if (!result) {
      message.error(t('core.setting.toast.backupNoResponse'))
      logger.error('导出数据备份失败: 未收到响应')
      return
    }
    if (result.success) {
      message.success(result.message || t('core.setting.toast.backupExported'))
      logger.info(`数据备份导出成功: ${result.zipPath || '路径未知'}`)
      if (result.zipPath) await window.electronAPI?.showItemInFolder?.(result.zipPath)
    } else if (result.error !== '用户取消') {
      const errorMsg = result.error || t('core.setting.toast.backupExportFailed')
      logger.error(`导出数据备份失败: ${errorMsg}`)
      message.error(errorMsg)
    }
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`导出数据备份失败: ${errorMsg}`)
    message.error(t('core.setting.toast.backupExportError', { error: errorMsg }))
  } finally {
    exportingDataBackup.value = false
  }
}
</script>
<template>
  <div class="tab-content">
    <SectionCard
      :title="t('core.setting.advanced.backupExportSection')"
      :icon="CloudDownloadOutlined"
    >
      <!-- 升级备份与整包数据备份由桌面端写入主机磁盘，且备份含明文凭据，远程网页不提供 -->
      <UpgradeBackupSettings v-if="!isRemoteWeb" />
      <SettingRow
        v-if="!isRemoteWeb"
        :label="t('core.setting.advanced.exportBackup')"
        :description="t('core.setting.advanced.backupDesc')"
      >
        <a-button type="primary" :loading="exportingDataBackup" @click="exportDataBackup">
          {{ t('core.setting.advanced.exportAction') }}
        </a-button>
      </SettingRow>

      <SettingRow
        :label="t('core.setting.advanced.exportLog')"
        :description="t('core.setting.advanced.exportLogDesc')"
      >
        <a-button :loading="exportingLogs" @click="exportLogsZip">
          {{ t('core.setting.advanced.exportAction') }}
        </a-button>
      </SettingRow>
    </SectionCard>

    <SectionCard :title="t('core.setting.advanced.runtimeDebugSection')" :icon="CodeOutlined">
      <SettingRow :label="t('core.setting.advanced.devToolsLabel')">
        <a-button @click="openDevTools">{{ t('core.setting.advanced.openDevTools') }}</a-button>
      </SettingRow>
    </SectionCard>
  </div>
</template>
