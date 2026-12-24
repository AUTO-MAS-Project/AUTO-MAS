<script setup lang="ts">
import { computed, nextTick, onMounted, onScopeDispose, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ExclamationCircleOutlined, WarningOutlined } from '@ant-design/icons-vue'
import AppModal, { type AppModalSize } from '@/components/ui/AppModal.vue'
import {
  desktopSessionDetachLabel,
  type DesktopSessionPrompt,
  type DesktopSessionPromptAction,
  type DesktopSessionPromptTarget,
} from '../../../electron/services/desktopSessionProtocol'

const { t } = useI18n()
const api = window.electronAPI
const logger = api?.getLogger('桌面分身')
const prompt = shallowRef<DesktopSessionPrompt | null>(null)
const modalOpen = computed({
  get: () => prompt.value !== null,
  set: () => {},
})
let lastRead = 0
let unsubscribe: (() => void) | undefined

const text = (key: string) => t(`bootstrap.desktopSession.${key}`)
const copy = {
  dispatch: ['mainFallbackTitle', 'mainFallbackConfirm'],
  takeover: ['takeoverTitle', 'takeoverConfirm'],
  close: ['closeTitle', 'closeQuestion'],
  'close-running': ['closeTitle', 'closeRunningQuestion'],
  'close-idle': ['closeTitle', 'closeQuestion'],
  'close-adopted': ['closeTitle', 'closeAdoptedQuestion'],
  quit: ['quitWithDesktopTitle', 'quitWithDesktopQuestion'],
  'close-failed': ['closeFailedTitle', 'closeFailed'],
} as const
// 尺寸档位与图标对齐 useConfirm：带列表或三个按钮的用 md，其余 sm；注销类按危险操作处理。
const look = {
  confirmation: { size: 'sm', icon: ExclamationCircleOutlined },
  dispatch: { size: 'md', icon: WarningOutlined },
  takeover: { size: 'sm', icon: WarningOutlined },
  close: { size: 'sm', icon: ExclamationCircleOutlined },
  'close-running': { size: 'md', icon: ExclamationCircleOutlined },
  'close-idle': { size: 'md', icon: ExclamationCircleOutlined },
  'close-adopted': { size: 'md', icon: ExclamationCircleOutlined },
  quit: { size: 'sm', icon: ExclamationCircleOutlined },
  'close-failed': { size: 'sm', icon: ExclamationCircleOutlined },
} as const satisfies Record<DesktopSessionPrompt['kind'], { size: AppModalSize; icon: unknown }>
const size = computed<AppModalSize>(() => (prompt.value ? look[prompt.value.kind].size : 'sm'))
const icon = computed(() => (prompt.value ? look[prompt.value.kind].icon : undefined))
const confirmation = computed(() => (prompt.value?.kind === 'confirmation' ? prompt.value : null))
const title = computed(() => {
  const current = prompt.value
  if (!current) return ''
  return current.kind === 'confirmation' ? current.title : text(copy[current.kind][0])
})
const description = computed(() =>
  prompt.value?.kind === 'confirmation'
    ? prompt.value.message
    : prompt.value
      ? text(
          prompt.value.kind === 'quit'
            ? prompt.value.risk.localSessionsActive
              ? 'quitWithLocalSessionsQuestion'
              : prompt.value.risk.controlMode !== 'mas'
                ? 'quitAdoptedQuestion'
                : 'quitWithDesktopQuestion'
            : copy[prompt.value.kind][1]
        )
      : ''
)
const notice = computed(() => prompt.value?.kind === 'close-failed')
const closePrompt = computed(() => {
  const current = prompt.value
  return current && 'risk' in current ? current : undefined
})

// 注销类与 useConfirm 的 danger 一致，默认聚焦取消；先于弹窗自身的聚焦落到按钮上，弹窗就不再抢焦点。
const cancelButton = shallowRef<{ $el?: HTMLElement } | null>(null)
watch(
  () => (confirmation.value ?? closePrompt.value)?.id,
  async id => {
    if (id === undefined) return
    await nextTick()
    // 弹窗首次打开时内容在下一帧才挂上，等一帧再聚焦。
    requestAnimationFrame(() => {
      if ((confirmation.value ?? closePrompt.value)?.id === id) cancelButton.value?.$el?.focus?.()
    })
  },
  { flush: 'post' }
)

function taskLabel(task: DesktopSessionPromptTarget): string {
  if (task.targetKind === 'unknown') return task.label
  return `${text(task.targetKind === 'queue' ? 'queueLabel' : 'scriptLabel')} · ${task.label}${task.reason ? ` — ${text('reasons.' + task.reason)}` : ''}`
}

async function readPrompt() {
  const id = ++lastRead
  try {
    const current = await api?.desktopSessionGetPrompt?.()
    if (id === lastRead) prompt.value = current ?? null
  } catch (error) {
    logger?.warn('读取分身弹窗失败', error)
  }
}

async function respond(action: DesktopSessionPromptAction) {
  const selected = prompt.value
  if (!selected) return
  prompt.value = null
  try {
    await api?.desktopSessionRespondToPrompt?.(selected.id, action)
  } catch (error) {
    logger?.warn('提交分身弹窗选择失败', error)
  } finally {
    // 关闭窗口可在当前选择送达前替换弹窗，以主进程当前弹窗为准。
    void readPrompt()
  }
}

onMounted(() => {
  unsubscribe = api?.onDesktopSessionPrompt?.(() => void readPrompt())
  void readPrompt()
})
onScopeDispose(() => {
  lastRead++
  unsubscribe?.()
})
</script>

<template>
  <AppModal
    v-model:open="modalOpen"
    :title="title"
    :size="size"
    :layer="confirmation ? 'nested' : 'default'"
    :icon="icon"
    footer="custom"
    :closable="false"
    :mask-closable="false"
    wrap-class-name="desktop-session-prompt"
    @cancel="respond(notice ? 'acknowledge' : 'cancel')"
  >
    <a-flex v-if="prompt" vertical gap="middle">
      <a-typography-text>{{ description }}</a-typography-text>
      <a-typography-text v-if="confirmation?.detail" type="secondary">{{
        confirmation.detail
      }}</a-typography-text>
      <template v-if="closePrompt">
        <a-flex v-if="closePrompt.risk.activeTasks" vertical>
          <a-typography-text strong>{{ text('closeActiveTasks') }}</a-typography-text>
          <a-typography-text type="secondary">{{
            text(closePrompt.kind === 'quit' ? 'closeActiveTasksHint' : 'previewClose.active')
          }}</a-typography-text>
        </a-flex>
        <a-typography-text
          v-if="closePrompt.kind !== 'quit' && closePrompt.risk.activeTaskNames?.length"
          >{{ closePrompt.risk.activeTaskNames.join(', ') }}</a-typography-text
        >
        <a-typography-text
          v-if="closePrompt.kind !== 'quit' && closePrompt.risk.pendingTasks"
          type="secondary"
          >{{ text('previewClose.pending') }}</a-typography-text
        >
        <a-flex v-if="closePrompt.risk.unmanagedPrograms === true" vertical>
          <a-typography-text strong>{{ text('closeUnmanagedPrograms') }}</a-typography-text>
          <a-typography-text>{{
            closePrompt.risk.unmanagedProcesses?.join(', ')
          }}</a-typography-text>
          <a-typography-text type="secondary">{{
            text('closeUnmanagedProgramsHint')
          }}</a-typography-text>
        </a-flex>
        <a-typography-text v-else-if="closePrompt.risk.unmanagedPrograms === null" type="secondary">
          {{ text('closeUnverifiedPrograms') }}
        </a-typography-text>
      </template>
      <section v-if="prompt.kind === 'dispatch'">
        <a-typography-text strong>{{ text('mainFallbackMainGroup') }}</a-typography-text>
        <ul class="task-list">
          <li v-for="(task, index) in prompt.main" :key="index">{{ taskLabel(task) }}</li>
        </ul>
      </section>
      <section v-if="prompt.kind === 'dispatch'">
        <a-typography-text strong>{{ text('mainFallbackDesktopGroup') }}</a-typography-text>
        <ul class="task-list">
          <li v-for="(task, index) in prompt.desktop" :key="index">{{ taskLabel(task) }}</li>
        </ul>
      </section>
    </a-flex>
    <template #footer>
      <a-space v-if="prompt" wrap>
        <a-button v-if="!notice" ref="cancelButton" @click="respond('cancel')">{{
          confirmation?.cancel ?? text('cancel')
        }}</a-button>
        <a-button
          v-if="confirmation"
          type="primary"
          :danger="confirmation.danger"
          @click="respond('confirm')"
        >
          {{ confirmation.confirm }}
        </a-button>
        <template v-if="prompt.kind === 'dispatch'">
          <a-button @click="respond('desktop')">{{ text('mainFallbackDesktopOnly') }}</a-button>
          <a-button type="primary" @click="respond('split')">{{
            text('mainFallbackContinue')
          }}</a-button>
        </template>
        <a-button v-if="prompt.kind === 'takeover'" type="primary" @click="respond('takeover')">
          {{ text('takeoverContinue') }}
        </a-button>
        <a-button v-if="prompt.kind === 'close-adopted'" @click="respond('detach')">
          {{ text('disconnectOnly') }}
        </a-button>
        <a-button v-if="prompt.kind === 'close-idle'" @click="respond('detach')">
          {{ text(desktopSessionDetachLabel(prompt.risk)) }}
        </a-button>
        <a-button v-if="prompt.kind === 'quit'" @click="respond('exit-only')">
          {{ text('quitOnlyContinue') }}
        </a-button>
        <a-button
          v-if="closePrompt"
          :type="closePrompt.kind === 'close-running' ? 'default' : 'primary'"
          danger
          :disabled="closePrompt.kind !== 'quit' && closePrompt.risk.activeTasks"
          @click="respond('logoff')"
        >
          {{ text(closePrompt.kind === 'quit' ? 'quitWithDesktopContinue' : 'closeLogoff') }}
        </a-button>
        <a-button v-if="prompt.kind === 'close-running'" type="primary" @click="respond('detach')">
          {{ text(desktopSessionDetachLabel(prompt.risk)) }}
        </a-button>
        <a-button v-if="notice" type="primary" @click="respond('acknowledge')">
          {{ text('acknowledge') }}
        </a-button>
      </a-space>
    </template>
  </AppModal>
</template>

<style scoped>
.task-list {
  margin: 4px 0 0;
  padding-inline-start: 24px;
  overflow-wrap: anywhere;
}

:global(body:not(:has(.title-bar)) .desktop-session-prompt .ant-modal-content) {
  display: flex;
  flex-direction: column;
  max-height: calc(100vh - 32px);
}

:global(body:not(:has(.title-bar)) .desktop-session-prompt .ant-modal-body) {
  min-height: 0;
  overflow-y: auto;
}

:global(body:not(:has(.title-bar)) .desktop-session-prompt .ant-modal-header),
:global(body:not(:has(.title-bar)) .desktop-session-prompt .ant-modal-footer) {
  flex-shrink: 0;
}
</style>
