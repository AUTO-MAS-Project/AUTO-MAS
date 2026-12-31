<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import SettingRow from '@/shared/ui/SettingRow.vue'
import { getConfig, saveConfig } from '@/core/config/config'

const { t } = useI18n()
const minimizeToTray = ref(false)
const savingTrayPreference = ref(false)

onMounted(async () => {
  try {
    minimizeToTray.value = (await getConfig()).desktopSessionMinimizeToTray === true
  } catch {
    message.error(t('bootstrap.localRdp.loadFailed'))
  }
})

async function changeMinimizeToTray(value: boolean) {
  savingTrayPreference.value = true
  try {
    await saveConfig({ desktopSessionMinimizeToTray: value })
    minimizeToTray.value = value
  } catch {
    message.error(t('bootstrap.desktopSession.trayPreferenceSaveFailed'))
  } finally {
    savingTrayPreference.value = false
  }
}
</script>

<template>
  <SettingRow :label="t('bootstrap.desktopSession.minimizeToTray')">
    <a-switch
      :checked="minimizeToTray"
      :aria-label="t('bootstrap.desktopSession.minimizeToTray')"
      :loading="savingTrayPreference"
      @change="changeMinimizeToTray"
    />
  </SettingRow>
</template>
