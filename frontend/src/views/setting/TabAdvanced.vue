<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { CloudDownloadOutlined, CodeOutlined } from '@ant-design/icons-vue'
import { message } from 'ant-design-vue'
import { onMounted, ref } from 'vue'
import { useLogExport } from '@/composables/useLogExport'
import SectionCard from '@/components/ui/SectionCard.vue'
import SettingRow from '@/components/ui/SettingRow.vue'
import UpgradeBackupSettings from './components/UpgradeBackupSettings.vue'
import { isRemoteWeb } from '@/utils/environment'
import { getConfig, saveConfig } from '@/utils/config'
import {
  normalizeOutputLogLevel,
  OUTPUT_LOG_LEVELS,
  type OutputLogLevel,
} from '../../../electron/utils/logOutputLevel'

const { t } = useI18n()

const { openDevTools } = defineProps<{
  openDevTools: () => void
}>()

const logger = window.electronAPI.getLogger('日志管理')
const logOutputLevel = ref<OutputLogLevel>()
const loadingLogOutputLevel = ref(true)
const savingLogOutputLevel = ref(false)
const logOutputLevelOptions = OUTPUT_LOG_LEVELS.map(level => ({ value: level, label: level }))

onMounted(async () => {
  if (isRemoteWeb) return
  try {
    logOutputLevel.value = normalizeOutputLogLevel(
      (await getConfig({ strict: true })).logOutputLevel
    )
  } catch (error) {
    logger.error('读取日志输出级别失败', error)
    message.error(t('core.setting.advanced.logOutputLevelLoadFailed'))
  } finally {
    loadingLogOutputLevel.value = false
  }
})

async function changeLogOutputLevel(level: OutputLogLevel) {
  savingLogOutputLevel.value = true
  try {
    await saveConfig({ logOutputLevel: level })
    logOutputLevel.value = level
  } catch {
    message.error(t('core.setting.toast.saveFailed'))
  } finally {
    savingLogOutputLevel.value = false
  }
}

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
      <div v-if="!isRemoteWeb" class="export-row">
        <div class="export-row-text">
          <span class="export-row-title">{{ t('core.setting.advanced.exportBackup') }}</span>
          <span class="export-row-desc">{{ t('core.setting.advanced.backupDesc') }}</span>
        </div>
        <a-button type="primary" :loading="exportingDataBackup" @click="exportDataBackup">
          {{ t('core.setting.advanced.exportAction') }}
        </a-button>
      </div>

      <div class="export-row">
        <div class="export-row-text">
          <span class="export-row-title">{{ t('core.setting.advanced.exportLog') }}</span>
          <span class="export-row-desc">{{ t('core.setting.advanced.exportLogDesc') }}</span>
        </div>
        <a-button :loading="exportingLogs" @click="exportLogsZip">
          {{ t('core.setting.advanced.exportAction') }}
        </a-button>
      </div>
    </SectionCard>

    <SectionCard :title="t('core.setting.advanced.runtimeDebugSection')" :icon="CodeOutlined">
      <SettingRow
        v-if="!isRemoteWeb"
        :label="t('core.setting.advanced.logOutputLevel')"
        :description="t('core.setting.advanced.logOutputLevelDesc')"
      >
        <a-select
          :value="logOutputLevel"
          :options="logOutputLevelOptions"
          :loading="loadingLogOutputLevel || savingLogOutputLevel"
          :disabled="!logOutputLevel || savingLogOutputLevel"
          :aria-label="t('core.setting.advanced.logOutputLevel')"
          style="width: 170px"
          @change="changeLogOutputLevel"
        />
      </SettingRow>
      <SettingRow :label="t('core.setting.advanced.devToolsLabel')">
        <a-button @click="openDevTools">{{ t('core.setting.advanced.openDevTools') }}</a-button>
      </SettingRow>
    </SectionCard>
  </div>
</template>

<style scoped>
/* 备份与导出：左说明右按钮，两条行分隔线与卡片内其它行一致 */
.export-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 48px;
  padding: 10px 0;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

.export-row:last-child {
  padding-bottom: 0;
  border-bottom: 0;
}

.export-row-text {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 2px;
}

.export-row-title {
  color: var(--ant-color-text);
  font-size: 14px;
  font-weight: 600;
  line-height: 22px;
}

.export-row-desc {
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 18px;
}
</style>
