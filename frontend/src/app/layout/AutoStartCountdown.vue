<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import {
  AutoStartDecision,
  Service,
  type AutoStartCountdownItem,
  type AutoStartCountdownSnapshot,
} from '@/api'
import { onConnected, onDisconnected } from '@/core/websocket/connection'
import { subscribe, unsubscribe } from '@/core/websocket/subscriptions'
import { WS_AUTO_START_COUNTDOWN, WS_ID_MAIN } from '@/core/websocket/types'
import AppModal from '@/shared/ui/AppModal.vue'

const { t } = useI18n()
const items = ref<AutoStartCountdownItem[]>([])
const sending = ref(new Set<string>())
const reasons: Record<string, string> = {
  startup: 'core.queue.runOnStart',
  timed: 'core.queue.scheduled',
  cycle: 'core.queue.triggers.cycleEnabled',
}
let revision = 0
let stale: ReturnType<typeof setTimeout> | undefined
let notice: Notification | undefined

function clear() {
  revision++
  items.value = []
  clearTimeout(stale)
  notice?.close()
  notice = undefined
}

function update(snapshot: AutoStartCountdownSnapshot) {
  if (!snapshot.items.length) return clear()
  revision++
  const first = !items.value.length
  items.value = snapshot.items
  clearTimeout(stale)
  stale = setTimeout(clear, 3500)
  // 全屏游戏中不主动抢焦点；点击系统通知才恢复窗口。
  if (
    first &&
    !document.hasFocus() &&
    window.electronAPI?.windowFocus &&
    typeof Notification !== 'undefined' &&
    Notification.permission === 'granted'
  ) {
    notice = new Notification(t('core.autoStart.title'), {
      body: items.value.map(item => item.name).join('、'),
      silent: true,
    })
    notice.onclick = () => void window.electronAPI.windowFocus()
  }
}

async function restore() {
  const version = ++revision
  try {
    const snapshot = await Service.getAutoStartCountdownApiDispatchAutoStartCountdownGet()
    if (revision === version) update(snapshot)
  } catch {
    // 断线后由下一次逐秒推送恢复，旧快照不能覆盖更新的选择。
  }
}

async function decide(token: string, action: AutoStartDecision.action) {
  if (sending.value.has(token)) return
  sending.value.add(token)
  try {
    const result = await Service.decideAutoStartApiDispatchAutoStartDecidePost({ token, action })
    if (result.code !== 200) {
      void restore()
      message.warning(t('core.autoStart.expired'))
      return
    }
    revision++
    items.value = items.value.filter(item => item.token !== token)
    if (!items.value.length) clear()
  } catch {
    message.error(t('core.autoStart.failed'))
  } finally {
    sending.value.delete(token)
  }
}

const subscription = subscribe({ id: WS_ID_MAIN, type: WS_AUTO_START_COUNTDOWN }, event =>
  update(event.data)
)
const disposeConnected = onConnected(restore)
const disposeDisconnected = onDisconnected(clear)
onMounted(restore)
onBeforeUnmount(() => {
  disposeConnected()
  disposeDisconnected()
  unsubscribe(subscription)
  clear()
})
</script>

<template>
  <AppModal
    :open="items.length > 0"
    :title="t('core.autoStart.title')"
    size="sm"
    footer="none"
    :closable="false"
    :keyboard="false"
    :mask-closable="false"
  >
    <section v-for="item in items" :key="item.token" class="auto-start">
      <b>{{ item.name }}</b> · {{ t(reasons[item.trigger]) }}
      <i18n-t keypath="core.autoStart.remaining" tag="p" scope="global">
        <template #count
          ><strong>{{ item.remaining }}</strong></template
        >
      </i18n-t>
      <a-progress :percent="(100 * item.remaining) / item.duration" :show-info="false" />
      <div class="actions">
        <a-button
          :disabled="sending.has(item.token)"
          @click="decide(item.token, AutoStartDecision.action.SKIP)"
        >
          {{ t('core.autoStart.skip') }}
        </a-button>
        <a-button
          type="primary"
          :disabled="sending.has(item.token)"
          @click="decide(item.token, AutoStartDecision.action.RUN)"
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
.auto-start :deep(p) {
  margin: 8px 0;
}
.auto-start :deep(.ant-progress) {
  margin-inline-end: 0;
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
