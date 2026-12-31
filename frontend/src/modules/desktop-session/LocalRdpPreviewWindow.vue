<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watchEffect } from 'vue'
import { Alert, Button, ConfigProvider, Select, theme } from 'ant-design-vue'
import { ExclamationCircleOutlined } from '@ant-design/icons-vue'
import AppModal from '@/shared/ui/AppModal.vue'
import { themeColors, type ThemeColor } from '@/core/appearance/themeColors'
import type {
  PreviewAnswer,
  PreviewPrompt,
  LocalRdpPreviewBridge,
  LocalRdpPreviewMode,
  LocalRdpPreviewState,
  LocalRdpPreviewTarget,
} from '../../../electron/services/localRdpPreviewProtocol'
import SessionPreviewFrame from './SessionPreviewFrame.vue'
import SessionPreviewControl from './SessionPreviewControl.vue'

const api = (window as Window & { rdpToolbar?: LocalRdpPreviewBridge }).rdpToolbar
const state = shallowRef<LocalRdpPreviewState>()
const preview = ref<InstanceType<typeof SessionPreviewFrame>>()
const busy = ref(false)
const picker = ref(false)
const restoring = ref(false)
const error = ref<'task' | 'control' | 'close'>()
const taskErrorCode = ref('')
const taskErrorText = computed(() => {
  const labels = state.value?.labels
  if (!labels) return ''
  return Object.prototype.hasOwnProperty.call(labels.taskErrors, taskErrorCode.value)
    ? labels.taskErrors[taskErrorCode.value]
    : labels.taskFailed
})
const showMasHint = ref(false)
let hintTimer: ReturnType<typeof setTimeout> | undefined
const prompt = shallowRef<PreviewPrompt>()
const promptOpen = ref(false)
let answer: PreviewAnswer = 'cancel'
let unsubscribe: (() => void) | undefined

function respond(choice: PreviewAnswer) {
  if (!promptOpen.value) return
  answer = choice
  promptOpen.value = false
}

// Keep the native child parked until the modal has finished fading out.
function sendAnswer() {
  if (promptOpen.value) return
  const current = prompt.value
  prompt.value = undefined
  if (current)
    void api?.answer(current.id, answer).catch(() => {
      error.value = 'close'
    })
}

const target = ref<string>()
const targets = shallowRef<LocalRdpPreviewTarget[]>([])
const media = window.matchMedia('(prefers-color-scheme: dark)')
const systemDark = ref(media.matches)
const dark = computed(() =>
  (state.value?.themeMode ?? 'system') === 'system'
    ? systemDark.value
    : state.value?.themeMode === 'dark'
)
const palette = computed(() => {
  const color = state.value?.themeColor as ThemeColor
  return {
    algorithm: dark.value ? theme.darkAlgorithm : theme.defaultAlgorithm,
    token: {
      colorPrimary: Object.prototype.hasOwnProperty.call(themeColors, color)
        ? themeColors[color]
        : themeColors.blue,
    },
  }
})
const status = computed(() =>
  state.value
    ? state.value.mode
      ? state.value.labels.channelConnected
      : state.value.labels.channelIdle
    : ''
)
const locked = computed(
  () => busy.value || picker.value || restoring.value || !!prompt.value || !state.value?.mode
)

watchEffect(() => {
  const root = document.documentElement
  const tokens = palette.value.algorithm({ ...theme.defaultSeed, ...palette.value.token })
  root.classList.toggle('dark', dark.value)
  root.style.colorScheme = dark.value ? 'dark' : 'light'
  root.style.backgroundColor = tokens.colorBgLayout
  root.style.setProperty('--ant-color-bg-container', tokens.colorBgContainer)
  if (state.value) root.lang = state.value.locale
})

let timer: ReturnType<typeof setInterval> | undefined
let frame = 0
let lastBounds = ''
let stateRequest = 0
function reportBounds() {
  if (frame || !api) return
  frame = requestAnimationFrame(() => {
    frame = 0
    const rect = preview.value?.viewport?.getBoundingClientRect()
    if (!rect) return
    const x = Math.ceil(rect.left)
    const y = Math.ceil(rect.top)
    const bounds = {
      x,
      y,
      width: Math.floor(rect.right) - x,
      height: Math.floor(rect.bottom) - y,
      clientWidth: document.documentElement.clientWidth,
      clientHeight: document.documentElement.clientHeight,
    }
    const key = JSON.stringify(bounds)
    if (key !== lastBounds && bounds.width > 0 && bounds.height > 0) {
      lastBounds = key
      void api.bounds(bounds).catch(() => {
        if (lastBounds === key) lastBounds = ''
      })
    }
  })
}

async function refresh() {
  if (!api) return
  const request = ++stateRequest
  try {
    const snapshot = await api.state()
    if (request === stateRequest) state.value = snapshot
  } catch {
    if (request === stateRequest && state.value) state.value = { ...state.value, mode: undefined }
  } finally {
    reportBounds()
  }
}

async function act(action: () => Promise<void>, kind: 'task' | 'control' = 'task') {
  if (busy.value) return
  busy.value = true
  stateRequest++
  error.value = undefined
  taskErrorCode.value = ''
  showMasHint.value = false
  try {
    await action()
  } catch (cause) {
    if (kind === 'task') taskErrorCode.value = String(cause).split(': ').at(-1) ?? ''
    error.value = kind
  } finally {
    await refresh()
    busy.value = false
  }
}

function changeMode(mode: LocalRdpPreviewMode) {
  if (!api || locked.value || state.value?.mode === mode) return
  void act(async () => {
    const confirmed = await api.control(mode)
    if (confirmed === 'mas') {
      showMasHint.value = true
      clearTimeout(hintTimer)
      hintTimer = setTimeout(() => {
        showMasHint.value = false
      }, 6000)
    }
  }, 'control')
}

function openPicker() {
  if (!api || locked.value) return
  void act(async () => {
    // 主进程在返回选项前已隐藏原生画面，弹窗不会被 HWND 盖住。
    targets.value = await api.tasks()
    target.value = undefined
    restoring.value = true
    picker.value = true
  })
}

function runOnce() {
  if (!api || !target.value || !picker.value) return
  const selected = target.value
  void act(async () => {
    await api.run(selected)
    picker.value = false
  })
}

function restorePreview() {
  // 等弹窗已离开渲染层，再在主进程恢复原生画面。
  if (!api || !restoring.value || picker.value) return
  void api
    .cancel()
    .catch(() => {
      error.value = 'task'
    })
    .finally(() => {
      restoring.value = false
    })
}

function systemThemeChanged(event: MediaQueryListEvent) {
  systemDark.value = event.matches
}

onMounted(() => {
  unsubscribe = api?.onPrompt(value => {
    if (value.kind === 'dismiss') {
      if (prompt.value?.id === value.id) {
        // The main process already cancelled this request. Do not answer it on fade-out.
        prompt.value = undefined
        promptOpen.value = false
      }
      return
    }
    answer = 'cancel'
    prompt.value = value
    promptOpen.value = true
    if (!state.value) void refresh()
  })
  media.addEventListener('change', systemThemeChanged)
  window.addEventListener('resize', reportBounds)
  reportBounds()
  void refresh()
  timer = setInterval(() => {
    if (!busy.value) void refresh()
  }, 1500)
})

onBeforeUnmount(() => {
  unsubscribe?.()
  clearTimeout(hintTimer)
  stateRequest++
  clearInterval(timer)
  cancelAnimationFrame(frame)
  media.removeEventListener('change', systemThemeChanged)
  window.removeEventListener('resize', reportBounds)
})
</script>

<template>
  <ConfigProvider :theme="palette">
    <SessionPreviewFrame
      ref="preview"
      class="local-preview"
      :status="state?.mode ? 'success' : 'default'"
      :text="status"
      :size="state?.mode ? state.size : undefined"
      @resize="reportBounds"
    >
      <template v-if="state" #actions>
        <SessionPreviewControl
          v-if="state.mode"
          :mode="state.mode"
          :mas-label="state.labels.controlMas"
          :manual-label="state.labels.controlManual"
          :mas-hint="state.labels.switchToMas"
          :manual-hint="state.labels.switchToManual"
          :disabled="locked"
          @change="changeMode"
        />
        <Button :disabled="locked" @click="openPicker">{{ state.labels.runOnce }}</Button>
      </template>
      <template #alerts>
        <Alert
          v-if="state && error && !picker"
          type="warning"
          show-icon
          :message="
            error === 'control'
              ? state.labels.controlFailed
              : error === 'close'
                ? state.labels.dialog.failed
                : taskErrorText
          "
        />
        <Alert
          v-else-if="showMasHint && state?.mode === 'mas'"
          type="info"
          show-icon
          :message="state.labels.switchToMas"
        />
      </template>
    </SessionPreviewFrame>
    <AppModal
      v-if="state"
      v-model:open="picker"
      size="sm"
      :title="state.labels.chooseTask"
      :ok-text="state.labels.runOnce"
      :cancel-text="state.labels.cancel"
      :ok-disabled="!target"
      :submitting="busy"
      :after-close="restorePreview"
      @ok="runOnce"
    >
      <Alert v-if="error" type="warning" show-icon :message="taskErrorText" />
      <Select
        v-model:value="target"
        class="task-target"
        :aria-label="state.labels.chooseTask"
        :placeholder="state.labels.chooseTask"
        :options="targets"
      />
    </AppModal>
    <AppModal
      v-if="state && prompt"
      :open="promptOpen"
      :title="prompt.kind === 'takeover' ? state.labels.dialog.takeover : state.labels.dialog.title"
      :icon="ExclamationCircleOutlined"
      size="md"
      layer="nested"
      footer="custom"
      :closable="false"
      :mask-closable="false"
      :after-close="sendAnswer"
      @cancel="respond('cancel')"
    >
      <a-flex vertical gap="middle">
        <a-typography-text v-if="prompt.kind === 'failure'">{{
          state.labels.dialog.failed
        }}</a-typography-text>
        <template v-else-if="prompt.kind === 'takeover'">
          <a-typography-text>{{ state.labels.dialog.takeoverHint }}</a-typography-text>
          <a-typography-text type="secondary">{{ state.labels.switchToMas }}</a-typography-text>
        </template>
        <template v-else>
          <a-typography-text>{{
            state.mode === 'mas' ? state.labels.dialog.mas : state.labels.dialog.manual
          }}</a-typography-text>
          <a-typography-text v-if="prompt.activeTasks" type="secondary">
            {{ state.labels.activeHint }} {{ prompt.activeTaskNames?.join(', ') }}
          </a-typography-text>
          <a-typography-text type="secondary">{{
            prompt.pendingTasks ? state.labels.pendingHint : state.labels.logoffWarning
          }}</a-typography-text>
        </template>
      </a-flex>
      <template #footer>
        <a-space>
          <Button @click="respond('cancel')">{{ state.labels.cancel }}</Button>
          <template v-if="prompt.kind === 'close'">
            <Button @click="respond('detach')">{{ state.labels.disconnect }}</Button>
            <Button
              type="primary"
              danger
              :disabled="prompt.activeTasks"
              @click="respond('logoff')"
              >{{ state.labels.logoffChannel }}</Button
            >
          </template>
          <Button
            v-if="prompt.kind === 'takeover'"
            type="primary"
            danger
            @click="respond('takeover')"
            >{{ state.labels.dialog.confirm }}</Button
          >
        </a-space>
      </template>
    </AppModal>
  </ConfigProvider>
</template>

<style scoped>
.local-preview {
  overflow: hidden;
}

.task-target {
  width: 100%;
}
</style>
