<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import SettingRow from '@/components/ui/SettingRow.vue'

const props = defineProps<{ active: boolean }>()
const { t } = useI18n()
const text = (key: string) => t(`bootstrap.desktopSession.childSwitch.${key}`)
const api = window.electronAPI
const supported = ref(false)
const enabled = ref<boolean>()
const busy = ref(false)
const status = computed(() =>
  text(enabled.value === undefined ? 'unknown' : enabled.value ? 'enabled' : 'disabled')
)
const action = computed(() =>
  text(enabled.value === undefined ? 'retry' : enabled.value ? 'disable' : 'enable')
)

async function readState() {
  const result = await api.localRdp?.('childState')
  enabled.value = typeof result?.enabled === 'boolean' ? result.enabled : undefined
}

async function refresh() {
  if (!props.active || busy.value || !api?.localRdp) return
  busy.value = true
  try {
    supported.value = (await api.desktopSessionSupported?.()) === true
    if (supported.value) await readState()
  } catch {
    enabled.value = undefined
  } finally {
    busy.value = false
  }
}

async function toggle() {
  const invoke = api?.localRdp
  if (!props.active || busy.value || !supported.value || !invoke) return
  if (enabled.value === undefined) return refresh()
  busy.value = true
  try {
    // 使用后端写入后复查的结果，不改变当前会话模式。
    const expectedMode = 'desktop-session'
    const target = !enabled.value
    const verified = target
      ? (await invoke('enableChild', { expectedMode })).enabled
      : (await invoke('disableChildForSwitch', { expectedMode })).disabled
    if (verified !== true) throw new Error('session_mode_unknown')
    enabled.value = target
  } catch (error) {
    const code = String(error).match(/([a-z][a-z0-9_]+)$/)?.[1]
    if (code === 'local_session_mode_busy' || code === 'session_app_transition') {
      message.error(t('bootstrap.desktopSession.errors.busy'))
    } else {
      message.error(text(code?.endsWith('_denied') ? 'denied' : 'failed'))
    }
    // 写入可能已完成但未收到回执，重新读取后再允许操作。
    enabled.value = undefined
    await readState().catch(() => undefined)
  } finally {
    busy.value = false
  }
}

watch(() => props.active, refresh, { immediate: true })
// 在预览窗口修复环境后，切回设置页时重新读取开关。
onMounted(() => window.addEventListener('focus', refresh))
onBeforeUnmount(() => window.removeEventListener('focus', refresh))
</script>

<template>
  <SettingRow v-if="supported" class="child-switch" :label="status">
    <a-button
      :type="enabled === false ? 'primary' : 'default'"
      :danger="enabled === true"
      :loading="busy"
      :disabled="busy || !active"
      @click="toggle"
    >
      {{ action }}
    </a-button>
  </SettingRow>
</template>

<style scoped>
.child-switch.ui-row {
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
}
</style>
