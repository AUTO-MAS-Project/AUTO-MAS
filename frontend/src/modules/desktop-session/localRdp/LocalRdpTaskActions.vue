<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { AppModal } from '@/shared/ui'
import type { TaskTarget } from '@/core/tasks/useTaskOptions'
import {
  localRdpConnectionAction,
  type LocalRdpChannel,
} from '../../../../electron/services/localRdpProtocol'

const props = defineProps<{
  channel: LocalRdpChannel
  available: boolean
  acting: boolean
  systemBusy: boolean
}>()
defineEmits<{ preview: []; logoff: []; connection: [] }>()
const { t, te } = useI18n()
const text = (key: string) => t(`bootstrap.localRdp.${key}`)
const open = ref(false)
const targets = ref<TaskTarget[]>([])
const selected = ref<string>()
const loading = ref(false)
const starting = ref(false)
const error = ref('')
const connectionAction = computed(() => localRdpConnectionAction(props.channel))
const unconfirmed = computed(() => props.channel.previewState === 'unconfirmed')
const show = computed(
  () =>
    !unconfirmed.value &&
    props.channel.phase === 'connected' &&
    props.channel.previewState !== 'opening' &&
    props.channel.previewState !== 'closing'
)
const available = computed(
  () =>
    props.available &&
    !unconfirmed.value &&
    !props.acting &&
    props.channel.previewState !== 'closing' &&
    (props.channel.phase === 'idle' ||
      props.channel.phase === 'connected' ||
      props.channel.phase === 'error')
)
const canRetryLogoff = computed(
  () =>
    !unconfirmed.value &&
    props.channel.phase === 'disconnecting' &&
    props.channel.canRetryLogoff === true &&
    props.channel.previewState !== 'closing'
)
const logoffDisabled = computed(
  () =>
    !props.available ||
    unconfirmed.value ||
    props.acting ||
    starting.value ||
    props.channel.previewState === 'closing' ||
    Boolean(props.channel.activeTasks) ||
    (!available.value && !canRetryLogoff.value)
)

watch(available, value => {
  if (!value && !starting.value) open.value = false
})
watch(open, (shown, _, cleanup) => {
  if (!shown) return
  let current = true
  cleanup(() => {
    current = false
  })
  selected.value = undefined
  targets.value = []
  error.value = ''
  loading.value = true
  // 与桌面分身、调度页从同一份宿主队列/托管快照取候选；不写入持久启动清单。
  void import('@/core/tasks/useTaskOptions')
    .then(({ fetchTaskTargets }) => fetchTaskTargets())
    .then(items => {
      if (current) targets.value = items
    })
    .catch(() => {
      if (current) error.value = text('taskLoadFailed')
    })
    .finally(() => {
      if (current) loading.value = false
    })
})

async function start() {
  const target = selected.value
  const invoke = window.electronAPI?.localRdp
  if (
    !invoke ||
    !available.value ||
    !target ||
    starting.value ||
    !targets.value.some(item => item.value === target)
  )
    return
  starting.value = true
  error.value = ''
  try {
    await invoke('startTask', { id: props.channel.id, target })
    open.value = false
    message.success(t('bootstrap.desktopSession.dispatched'))
  } catch (cause) {
    const code = String(cause).split(': ').at(-1)
    const dispatchKey = `bootstrap.desktopSession.dispatchReasons.${code}`
    if (code && te(dispatchKey)) error.value = t(dispatchKey)
    else if (
      code === 'plugin_unavailable' ||
      code === 'invalid_device' ||
      code === 'plugin_unsupported'
    )
      error.value = t(`bootstrap.desktopSession.reasons.${code}`)
    else
      error.value = text(
        code === 'local_channel_unavailable'
          ? 'taskChannelUnavailable'
          : code === 'unsupported_target'
            ? 'taskUnsupported'
            : code === 'target_missing'
              ? 'taskMissing'
              : 'taskFailed'
      )
  } finally {
    starting.value = false
  }
}
</script>

<template>
  <a-button
    v-if="channel.previewState !== 'attached' && !unconfirmed"
    type="link"
    size="small"
    :disabled="!available || starting"
    @click="open = true"
  >
    {{ text('runOnce') }}
  </a-button>
  <a-button
    v-if="show"
    type="link"
    size="small"
    :disabled="!props.available || acting"
    @click="$emit('preview')"
  >
    {{ text('showPreview') }}
  </a-button>
  <a-button
    v-if="show || canRetryLogoff"
    type="link"
    size="small"
    danger
    :title="channel.activeTasks ? t('bootstrap.desktopSession.previewClose.active') : undefined"
    :disabled="logoffDisabled"
    @click="$emit('logoff')"
  >
    {{ text('logoffChannel') }}
  </a-button>
  <a-button
    v-if="connectionAction && connectionAction !== 'disconnect'"
    type="link"
    size="small"
    :disabled="
      !props.available ||
      (acting && connectionAction !== 'cancel') ||
      (systemBusy && connectionAction === 'connect')
    "
    @click="$emit('connection')"
  >
    {{ text(connectionAction) }}
  </a-button>
  <AppModal
    v-model:open="open"
    :title="t('bootstrap.localRdp.taskTitle', { name: channel.username })"
    :ok-text="text('runOnce')"
    :ok-disabled="!selected || loading || !available"
    :submitting="starting"
    @ok="start"
  >
    <a-select
      v-model:value="selected"
      show-search
      option-filter-prop="label"
      style="width: 100%"
      :options="targets"
      :loading="loading"
      :disabled="starting"
      :placeholder="text('chooseTask')"
      :aria-label="text('chooseTask')"
    />
    <a-alert v-if="error" type="error" show-icon :message="error" />
  </AppModal>
</template>
