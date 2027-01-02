<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { CloseOutlined } from '@ant-design/icons-vue'
import { Service } from '@/api'
import { useTaskApi } from '@/core/tasks/useTaskApi'
import { useTaskRuntimeState } from '@/core/tasks/useTaskRuntimeState'
import { connectionState } from '@/core/websocket/connection'
import AppModal from '@/shared/ui/AppModal.vue'

const { t } = useI18n()
const { tasks } = useTaskRuntimeState()
const { stopTask } = useTaskApi()
const connection = connectionState()
// 按操作和运行 UUID 去重，结束等待的请求不能挡住停止请求。
const sending = reactive({ run: new Set<string>(), skip: new Set<string>() })
const reasons: Record<string, string> = {
  startup: 'core.queue.runOnStart',
  timed: 'core.queue.scheduled',
  cycle: 'core.queue.triggers.cycleEnabled',
}

// 运行树由常驻订阅与重连快照统一维护。这里只刷新显示，绝不在本地到点时派发任务。
const now = ref(Date.now())
const pending = computed(() => {
  if (connection.value !== 'open') return []
  return [...tasks.value.values()].flatMap(task => {
    if (task.phase !== 'active' || task.stopping || !task.countdownDeadline) return []
    return [
      {
        taskId: task.taskId,
        name: task.taskName,
        trigger: task.trigger,
        deadline: Date.parse(task.countdownDeadline),
      },
    ]
  })
})
const items = computed(() =>
  pending.value.flatMap(task => {
    const remaining = Math.ceil((task.deadline - now.value) / 1000)
    return remaining > 0 ? [{ ...task, remaining }] : []
  })
)

watch(
  () => pending.value.length > 0,
  (active, _, cleanup) => {
    if (!active) return
    now.value = Date.now()
    const timer = setInterval(() => {
      now.value = Date.now()
    }, 250)
    cleanup(() => clearInterval(timer))
  },
  { immediate: true }
)

watch(
  () => items.value.map(item => item.taskId).join(','),
  (_, __, cleanup) => {
    if (
      !items.value.length ||
      document.hasFocus() ||
      !window.electronAPI?.windowFocus ||
      typeof Notification === 'undefined' ||
      Notification.permission !== 'granted'
    )
      return
    const notice = new Notification(t('core.autoStart.title'), {
      body: items.value.map(item => item.name).join('、'),
      silent: true,
    })
    notice.onclick = () => void window.electronAPI.windowFocus()
    cleanup(() => notice.close())
  },
  { immediate: true }
)

async function decide(taskId: string, action: 'run' | 'skip') {
  const inFlight = sending[action]
  if (inFlight.has(taskId)) return
  inFlight.add(taskId)
  try {
    if (action === 'skip') {
      await stopTask(taskId)
      return
    }
    const result = await Service.finishCountdownApiDispatchCountdownFinishPost({ taskId })
    if (result.code === 404) message.warning(t('core.autoStart.expired'))
    else if (result.code !== 200) message.error(t('core.autoStart.failed'))
  } catch {
    message.error(t('core.autoStart.failed'))
  } finally {
    inFlight.delete(taskId)
  }
}
</script>

<template>
  <AppModal
    :open="items.length > 0"
    :title="t('core.autoStart.title')"
    size="sm"
    footer="none"
    :closable="items.length === 1"
    :keyboard="items.length === 1"
    :mask-closable="false"
    @cancel="items.length === 1 && decide(items[0].taskId, 'skip')"
  >
    <section v-for="item in items" :key="item.taskId" class="auto-start">
      <div class="heading">
        <span
          ><b>{{ item.name }}</b> · {{ t(reasons[item.trigger]) }}</span
        >
        <a-button
          v-if="items.length > 1"
          type="text"
          size="small"
          :aria-label="t('core.autoStart.skip') + ' · ' + item.name"
          :disabled="sending.skip.has(item.taskId)"
          @click="decide(item.taskId, 'skip')"
        >
          <CloseOutlined />
        </a-button>
      </div>
      <i18n-t keypath="core.autoStart.remaining" tag="p" scope="global">
        <template #count
          ><strong>{{ item.remaining }}</strong></template
        >
      </i18n-t>
      <div class="actions">
        <a-button :disabled="sending.skip.has(item.taskId)" @click="decide(item.taskId, 'skip')">
          {{ t('core.autoStart.skip') }}
        </a-button>
        <a-button
          type="primary"
          :disabled="sending.run.has(item.taskId)"
          @click="decide(item.taskId, 'run')"
        >
          {{ t('core.autoStart.run') }}
        </a-button>
      </div>
    </section>
  </AppModal>
</template>
<style scoped>
.auto-start {
  overflow-wrap: anywhere;
}
.auto-start + .auto-start {
  margin-top: 24px;
}
.heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.auto-start :deep(p) {
  margin: 8px 0;
}
strong {
  color: var(--ant-color-primary);
  font-size: 24px;
  font-variant-numeric: tabular-nums;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 16px;
}
</style>
