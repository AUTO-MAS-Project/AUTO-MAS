<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { CloudDownloadOutlined, StopOutlined } from '@ant-design/icons-vue'
import { SettingRow } from '@/components/ui'
import { localRdpErrorText } from './localRdpErrorText'
import type {
  LocalRdpComponentProgress,
  LocalRdpComponentStatus,
} from '../../../electron/services/localRdpProtocol'

const props = defineProps<{
  active: boolean
  supported: boolean
  localMode: boolean
  busy: boolean
}>()

const emit = defineEmits<{
  updated: [status: LocalRdpComponentStatus]
  installed: []
}>()

const { t } = useI18n()
const ct = (key: string, params?: Record<string, string>) =>
  params
    ? t(`bootstrap.localRdp.component.${key}`, params)
    : t(`bootstrap.localRdp.component.${key}`)

const status = ref<LocalRdpComponentStatus>()
const progress = ref<LocalRdpComponentProgress>()
const downloading = ref(false)
const downloadError = ref('')
let disposed = false
let initiatedHere = false
let unsubscribeProgress: (() => void) | undefined
let unsubscribeStatus: (() => void) | undefined

function isComponentStatus(value: unknown): value is LocalRdpComponentStatus {
  return (
    value !== null &&
    typeof value === 'object' &&
    'status' in value &&
    'filesReady' in value &&
    typeof (value as { filesReady?: unknown }).filesReady === 'boolean'
  )
}

function applyStatus(next: LocalRdpComponentStatus) {
  if (disposed) return
  status.value = next
  downloading.value = next.downloading
  if (next.progress) progress.value = next.progress
  else if (!next.downloading) progress.value = undefined
  emit('updated', next)
}

async function refresh() {
  const invoke = window.electronAPI?.localRdp
  if (!invoke || !props.supported) return
  try {
    const result = await invoke('componentStatus')
    if (isComponentStatus(result)) applyStatus(result)
  } catch {
    // 兼容未提供组件状态接口的环境，不干扰其余设置项显示。
  }
}

const tagColor = computed(() => {
  switch (status.value?.status) {
    case 'ready':
      return 'success'
    case 'dev':
      return 'processing'
    case 'missing':
    case 'outdated':
      return 'warning'
    default:
      return 'default'
  }
})

const tagLabel = computed(() => {
  switch (status.value?.status) {
    case 'ready':
      return ct('ready')
    case 'dev':
      return ct('dev')
    case 'outdated':
      return ct('outdated')
    case 'missing':
      return ct('missing')
    default:
      return ''
  }
})

const versionSummary = computed(() => {
  const current = status.value
  if (!current || !current.requiredVersion) return ''
  if (current.status === 'outdated') {
    return ct('versionMismatch', {
      installed: current.installedVersion ?? ct('versionUnknown'),
      required: current.requiredVersion,
    })
  }
  return ct('versionInfo', { required: current.requiredVersion })
})

const notice = computed<{ type: 'warning' | 'info'; text: string } | null>(() => {
  const current = status.value
  if (!current) return null
  if (current.status === 'missing') {
    return {
      type: 'warning',
      text: ct('missingNotice', { required: current.requiredVersion ?? ct('versionUnknown') }),
    }
  }
  if (current.status === 'outdated') {
    return {
      type: 'warning',
      text: ct('outdatedNotice', {
        installed: current.installedVersion ?? ct('versionUnknown'),
        required: current.requiredVersion ?? ct('versionUnknown'),
      }),
    }
  }
  if (current.status === 'dev') {
    return {
      type: current.filesReady ? 'info' : 'warning',
      text: current.filesReady ? ct('devNotice') : ct('devMissingNotice'),
    }
  }
  return null
})

const canDownload = computed(() => {
  const current = status.value
  if (!current || !props.supported || !props.localMode) return false
  if (current.devLocked || downloading.value || props.busy) return false
  return current.status === 'missing' || current.status === 'outdated' || current.status === 'ready'
})

const showDownloadButton = computed(() => {
  const current = status.value
  if (!current || current.devLocked) return false
  return current.status === 'missing' || current.status === 'outdated' || current.status === 'ready'
})

const downloadLabel = computed(() => {
  if (downloading.value) return ct('downloading')
  if (status.value?.status === 'outdated') return ct('update')
  if (status.value?.status === 'ready') return ct('redownload')
  return ct('download')
})

function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${bytes} B`
}

const progressText = computed(() => {
  const current = progress.value
  if (!current) return ''
  switch (current.phase) {
    case 'metadata':
      return ct('phaseMetadata')
    case 'downloading': {
      const base = ct('phaseDownloading', { version: current.version })
      if (current.totalBytes <= 0) return base
      const size = `${formatSize(current.loadedBytes)} / ${formatSize(current.totalBytes)}`
      const speed =
        current.bytesPerSecond && current.bytesPerSecond > 0
          ? ` · ${formatSize(current.bytesPerSecond)}/s`
          : ''
      return `${base} (${size}${speed})`
    }
    case 'verifying':
      return ct('phaseVerifying')
    case 'extracting':
      return ct('phaseExtracting')
    case 'installing':
      return ct('phaseInstalling')
    default:
      return ''
  }
})

async function startDownload() {
  const invoke = window.electronAPI?.localRdp
  if (!invoke || !canDownload.value) return
  initiatedHere = true
  downloading.value = true
  downloadError.value = ''
  try {
    const next = await invoke('downloadComponent')
    if (disposed) return
    if (isComponentStatus(next)) applyStatus(next)
    message.success(ct('downloadSucceeded'))
    emit('installed')
  } catch (error) {
    if (disposed) return
    const raw = error instanceof Error ? error.message : String(error)
    if (raw.includes('local_rdp_component_cancelled')) {
      message.warning(ct('downloadCancelled'))
    } else {
      const text = localRdpErrorText(error, ct('downloadFailed'), t)
      downloadError.value = text
      message.error(text)
    }
    await refresh()
  } finally {
    initiatedHere = false
    if (!disposed) {
      downloading.value = false
      progress.value = undefined
    }
  }
}

async function cancelDownload() {
  const invoke = window.electronAPI?.localRdp
  if (!invoke || !downloading.value) return
  try {
    const next = await invoke('cancelComponentDownload')
    if (isComponentStatus(next)) applyStatus(next)
  } catch {
    // 取消指令失败时等待下载自然收敛并刷新状态。
  }
}

watch(
  () => [props.active, props.supported] as const,
  ([active, supported]) => {
    if (active && supported) void refresh()
  },
  { immediate: true }
)

if (typeof window !== 'undefined' && window.electronAPI?.onLocalRdpComponentProgress) {
  unsubscribeProgress = window.electronAPI.onLocalRdpComponentProgress(next => {
    if (disposed) return
    downloading.value = true
    progress.value = next
  })
}

if (typeof window !== 'undefined' && window.electronAPI?.onLocalRdpComponentStatus) {
  unsubscribeStatus = window.electronAPI.onLocalRdpComponentStatus(next => {
    if (disposed || !isComponentStatus(next)) return
    const wasDownloading = downloading.value
    applyStatus(next)
    if (initiatedHere || !wasDownloading || next.downloading) return
    if (next.outcome === 'failed') {
      downloadError.value = localRdpErrorText(
        new Error(next.error ?? 'local_rdp_component_install_failed'),
        ct('downloadFailed'),
        t
      )
    } else if (next.outcome === 'installed' && next.status === 'ready') {
      downloadError.value = ''
      emit('installed')
    }
  })
}

onBeforeUnmount(() => {
  disposed = true
  unsubscribeProgress?.()
  unsubscribeStatus?.()
})

defineExpose({ refresh })
</script>

<template>
  <SettingRow v-if="status" stacked :label="ct('title')" :hint="ct('hint')">
    <div class="component-header">
      <a-tag v-if="tagLabel" :color="tagColor">{{ tagLabel }}</a-tag>
      <span v-if="versionSummary" class="component-version">{{ versionSummary }}</span>
      <a-button
        v-if="showDownloadButton"
        :type="status.status === 'ready' ? 'default' : 'primary'"
        size="small"
        :loading="downloading"
        :disabled="!canDownload"
        @click="startDownload"
      >
        <template #icon><CloudDownloadOutlined /></template>
        {{ downloadLabel }}
      </a-button>
      <a-button v-if="downloading" size="small" @click="cancelDownload">
        <template #icon><StopOutlined /></template>
        {{ ct('cancelDownload') }}
      </a-button>
    </div>

    <div v-if="downloading && progress" class="component-progress">
      <span class="component-progress-text">{{ progressText }}</span>
      <a-progress :percent="progress.percent" size="small" />
    </div>

    <a-alert
      v-if="notice"
      :type="notice.type"
      show-icon
      class="component-alert"
      :message="notice.text"
    />
    <a-alert
      v-if="downloadError"
      type="error"
      show-icon
      class="component-alert"
      :message="downloadError"
    />
  </SettingRow>
</template>

<style scoped>
.component-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  width: 100%;
}
.component-version {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
}
.component-progress {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  margin-top: 8px;
}
.component-progress-text {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 18px;
}
.component-alert {
  width: 100%;
  margin-top: 8px;
}
</style>
