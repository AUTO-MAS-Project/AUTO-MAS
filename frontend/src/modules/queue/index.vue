<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useEventListener, useMediaQuery } from '@vueuse/core'
import { PlusOutlined, SearchOutlined } from '@ant-design/icons-vue'
import { AppModal, AppPage, PageHeader } from '@/shared/ui'
import type { QueueItemRow } from './useQueueItems'
import { useQueueAccountOptions, summarizeQueueAccounts } from './useQueueAccountOptions'
import { useQueueScripts } from './useQueueScripts'
import { useQueueWorkspaceData, type QueueWorkspaceRecord } from './useQueueWorkspace'
import { useQueueWorkspaceMutations } from './useQueueWorkspaceMutations'
import {
  loadInspectorWidth,
  loadShowQueueDetails,
  saveInspectorWidth,
  saveShowQueueDetails,
} from './queueOrder'
import QueueDeleteButton from './components/QueueDeleteButton.vue'
import QueueInspectorHeader from './components/QueueInspectorHeader.vue'
import QueueListPane from './components/QueueListPane.vue'
import QueueStepEditor from './components/QueueStepEditor.vue'
import QueueRulesEditor from './components/QueueRulesEditor.vue'
import QueueScriptPicker from './components/QueueScriptPicker.vue'

defineOptions({ name: 'QueueManager' })

const { t } = useI18n()
const isSmall = useMediaQuery('(max-width: 970px)')
const listPaneRef = ref<{ scrollEl?: HTMLElement }>()
const editorBodyRef = ref<HTMLElement>()
const workspaceBodyRef = ref<HTMLElement>()

const MIN_INSPECTOR_WIDTH = 360
const MAX_INSPECTOR_WIDTH = 760
const MIN_LIST_WIDTH = 320
const inspectorWidth = ref<number | null>(loadInspectorWidth())
const resizing = ref(false)

const clampInspectorWidth = (raw: number, totalWidth?: number): number => {
  const maxByContainer = totalWidth
    ? Math.max(MIN_INSPECTOR_WIDTH, totalWidth - MIN_LIST_WIDTH)
    : MAX_INSPECTOR_WIDTH
  return Math.round(Math.min(Math.max(raw, MIN_INSPECTOR_WIDTH), Math.min(MAX_INSPECTOR_WIDTH, maxByContainer)))
}

const workspaceBodyStyle = computed(() =>
  !isSmall.value && inspectorWidth.value !== null
    ? { '--inspector-width': `${clampInspectorWidth(inspectorWidth.value)}px` }
    : undefined
)

let dragPointerId: number | null = null

const startResize = (event: PointerEvent) => {
  if (isSmall.value || event.button !== 0 || !workspaceBodyRef.value) return
  const target = event.currentTarget as HTMLElement | null
  dragPointerId = event.pointerId
  resizing.value = true
  target?.setPointerCapture(event.pointerId)
  event.preventDefault()
}

const moveResize = (event: PointerEvent) => {
  if (!resizing.value || dragPointerId !== event.pointerId || !workspaceBodyRef.value) return
  const rect = workspaceBodyRef.value.getBoundingClientRect()
  inspectorWidth.value = clampInspectorWidth(rect.right - event.clientX, rect.width)
}

const endResize = (event: PointerEvent) => {
  if (!resizing.value || dragPointerId !== event.pointerId) return
  const target = event.currentTarget as HTMLElement | null
  if (target?.hasPointerCapture(event.pointerId)) target.releasePointerCapture(event.pointerId)
  dragPointerId = null
  resizing.value = false
  saveInspectorWidth(inspectorWidth.value)
}

const resetInspectorWidth = () => {
  inspectorWidth.value = null
  saveInspectorWidth(null)
}

const onResizerKeydown = (event: KeyboardEvent) => {
  if (isSmall.value || !workspaceBodyRef.value) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  event.preventDefault()
  const rect = workspaceBodyRef.value.getBoundingClientRect()
  const current =
    inspectorWidth.value ??
    (workspaceBodyRef.value.querySelector('.queue-inspector')?.getBoundingClientRect().width || 520)
  const step = event.shiftKey ? 64 : 24
  const next = clampInspectorWidth(current + (event.key === 'ArrowLeft' ? step : -step), rect.width)
  inspectorWidth.value = next
  saveInspectorWidth(next)
}

const search = ref('')
const detailed = ref(loadShowQueueDetails())
const collapsed = ref<string[]>([])
const activeQueueId = ref('')
const selectedItemId = ref('')
const panelMode = ref<'step' | 'rules' | 'add' | 'replace'>('step')
const showPanelOnSmall = ref(false)
const pendingReplace = ref<{
  queue: QueueWorkspaceRecord
  row: QueueItemRow
  scriptId: string
} | null>(null)
const replaceUserIds = ref<string[]>([])

useEventListener(window, 'keydown', (event: KeyboardEvent) => {
  if (event.key === 'Escape' && isSmall.value && showPanelOnSmall.value && !pendingReplace.value) {
    showPanelOnSmall.value = false
  }
})

watch(detailed, saveShowQueueDetails)

const { catalog, getScript, getScriptName, refreshCatalog } = useQueueScripts()
const {
  queues,
  loading,
  loadError,
  lastFresh,
  timingSummary,
  displayTime,
  recordChange,
  loadQueueLists,
  refreshQueueConfig,
  fetchAllQueues,
  persistQueueOrder,
} = useQueueWorkspaceData()

const filter = computed(() => search.value.trim().toLowerCase())
const matches = (text: string) => text.toLowerCase().includes(filter.value)

const visibleQueues = computed(() => {
  if (!filter.value) return queues.value
  return queues.value.filter(
    q => matches(q.name) || q.items.some(row => matches(getScriptName(row.script)))
  )
})

const totalTasks = computed(() => queues.value.reduce((sum, q) => sum + q.items.length, 0))
const activeQueue = computed(() => queues.value.find(q => q.id === activeQueueId.value))
const selectedIndex = computed(() =>
  activeQueue.value ? activeQueue.value.items.findIndex(r => r.id === selectedItemId.value) : -1
)
const selectedRow = computed(() =>
  activeQueue.value && selectedIndex.value >= 0
    ? activeQueue.value.items[selectedIndex.value]
    : undefined
)

const allVisibleRows = computed(() =>
  visibleQueues.value.flatMap(q => q.items.map(row => ({ queue: q, row })))
)
const currentFlatIndex = computed(() =>
  allVisibleRows.value.findIndex(entry => entry.row.id === selectedItemId.value)
)

const allScriptIds = computed(() => {
  const ids = new Set<string>()
  for (const q of queues.value) {
    for (const row of q.items) {
      if (row.script && row.script !== '-') ids.add(row.script)
    }
  }
  if (pendingReplace.value?.scriptId) ids.add(pendingReplace.value.scriptId)
  return [...ids].sort()
})

const {
  data: accountSnapshot,
  isFetching: accountsLoading,
  refetch: refetchAccounts,
} = useQueueAccountOptions(allScriptIds)

const accountOptions = computed(() => accountSnapshot.value?.options ?? {})
const accountSummary = (row: QueueItemRow) =>
  summarizeQueueAccounts(row.userIds, accountOptions.value[row.script])

const sessionLabels = computed<Record<string, string>>(() => ({
  inherit: t('bootstrap.desktopSession.inherit'),
  main: t('bootstrap.desktopSession.mainFallbackMainGroup'),
  child_session: t('bootstrap.desktopSession.title'),
}))
const sessionLabel = (session: string) => sessionLabels.value[session] ?? session

function revealPanel(
  q: QueueWorkspaceRecord | undefined,
  row?: QueueItemRow,
  mode?: 'step' | 'rules' | 'add' | 'replace'
) {
  if (!q) {
    activeQueueId.value = ''
    selectedItemId.value = ''
    showPanelOnSmall.value = false
    return
  }
  activeQueueId.value = q.id
  selectedItemId.value = row?.id ?? ''
  panelMode.value = mode ?? (row ? 'step' : 'rules')
  showPanelOnSmall.value = true
  collapsed.value = collapsed.value.filter(id => id !== q.id)
  nextTick(() => {
    if (editorBodyRef.value) editorBodyRef.value.scrollTop = 0
  })
}

const mutations = useQueueWorkspaceMutations({
  queues,
  getScriptName,
  loadQueueLists,
  refreshQueueConfig,
  recordChange,
  persistQueueOrder,
  onQueueCreated: q => {
    search.value = ''
    revealPanel(q, undefined, 'add')
    nextTick(() => {
      if (listPaneRef.value?.scrollEl) listPaneRef.value.scrollEl.scrollTop = 0
    })
  },
  onQueueDeleted: (queueId, fallback) => {
    collapsed.value = collapsed.value.filter(id => id !== queueId)
    if (activeQueueId.value === queueId) {
      revealPanel(fallback, fallback?.items[0], fallback?.items[0] ? 'step' : 'rules')
      showPanelOnSmall.value = false
    }
  },
  onItemAdded: (q, row) => revealPanel(q, row, 'step'),
  onItemRemoved: (q, index) => {
    const next = q.items[Math.min(index, q.items.length - 1)]
    revealPanel(q, next, next ? 'step' : 'rules')
  },
})

function toggleFold(queueId: string) {
  collapsed.value = collapsed.value.includes(queueId)
    ? collapsed.value.filter(id => id !== queueId)
    : [...collapsed.value, queueId]
}

function toggleAllFold() {
  collapsed.value = collapsed.value.length ? [] : queues.value.map(q => q.id)
}

function stepAcross(delta: number) {
  const target = allVisibleRows.value[currentFlatIndex.value + delta]
  if (target) revealPanel(target.queue, target.row, 'step')
}

function selectFirstHit() {
  const first = visibleQueues.value[0]
  if (!first) return
  const matched = first.items.find(row => matches(getScriptName(row.script))) ?? first.items[0]
  revealPanel(first, matched, first.items.length ? 'step' : 'add')
}

async function onPickScript(scriptId: string) {
  const q = activeQueue.value
  if (!q) return
  if (panelMode.value === 'replace' && selectedRow.value) {
    const row = selectedRow.value
    if (row.script === scriptId) {
      revealPanel(q, row, 'step')
      return
    }
    if (row.userIds !== null) {
      pendingReplace.value = { queue: q, row, scriptId }
      replaceUserIds.value = []
      return
    }
    const ok = await mutations.updateItemScope(
      q,
      row,
      { script: scriptId, userIds: null },
      t('core.queue.item.colScript'),
      getScriptName(row.script),
      getScriptName(scriptId)
    )
    if (ok) revealPanel(q, row, 'step')
    return
  }
  await mutations.addItem(q, scriptId)
}

async function confirmReplaceScript() {
  const pending = pendingReplace.value
  if (!pending || !replaceUserIds.value.length) return
  const users = accountOptions.value[pending.scriptId]?.users ?? []
  const value =
    replaceUserIds.value.length === users.length && users.length > 0
      ? null
      : [...replaceUserIds.value]
  const ok = await mutations.updateItemScope(
    pending.queue,
    pending.row,
    { script: pending.scriptId, userIds: value },
    t('core.queue.item.colScript'),
    getScriptName(pending.row.script),
    getScriptName(pending.scriptId)
  )
  if (ok) {
    pendingReplace.value = null
    replaceUserIds.value = []
    revealPanel(pending.queue, pending.row, 'step')
  }
}

async function onDeleteCurrent() {
  const q = activeQueue.value
  if (!q) return
  if (selectedRow.value) await mutations.deleteItem(q, selectedRow.value.id)
  else await mutations.deleteQueue(q.id)
}

const pendingReplaceUsers = computed(() =>
  pendingReplace.value ? (accountOptions.value[pendingReplace.value.scriptId]?.users ?? []) : []
)

onMounted(async () => {
  await Promise.all([refreshCatalog(), fetchAllQueues()])
  if (queues.value.length && !activeQueueId.value) {
    const first = queues.value[0]
    activeQueueId.value = first.id
    selectedItemId.value = first.items[0]?.id ?? ''
    panelMode.value = first.items.length ? 'step' : 'rules'
  }
})
</script>

<template>
  <AppPage layout="fill" class="queue-workspace">
    <PageHeader :title="t('core.queue.title')">
      <template v-if="queues.length" #meta>
        <span class="counts">
          {{ t('core.queue.flow.summaryCount', { queues: queues.length, tasks: totalTasks }) }}
        </span>
      </template>
      <template #actions>
        <a-input
          v-if="queues.length"
          v-model:value="search"
          allow-clear
          class="search"
          :placeholder="t('core.queue.flow.searchPlaceholder')"
          @press-enter="selectFirstHit"
        >
          <template #prefix><SearchOutlined /></template>
        </a-input>
        <a-button v-if="queues.length" type="primary" size="large" @click="mutations.createQueue()">
          <template #icon><PlusOutlined /></template>
          {{ t('core.queue.create') }}
        </a-button>
      </template>
    </PageHeader>

    <div v-if="loading" class="workspace-loading">
      <a-spin size="large" :tip="t('core.queue.loading')" />
    </div>

    <a-alert
      v-else-if="loadError"
      type="error"
      show-icon
      :message="loadError"
      style="margin-block: 16px"
    >
      <template #action>
        <a-button size="small" @click="fetchAllQueues()">{{ t('core.common.retry') }}</a-button>
      </template>
    </a-alert>

    <div
      v-else
      ref="workspaceBodyRef"
      class="workspace-body"
      :class="{ detailed, 'is-resizing': resizing }"
      :style="workspaceBodyStyle"
    >
      <QueueListPane
        v-model:queues="queues"
        v-model:detailed="detailed"
        ref="listPaneRef"
        :visible-queues="visibleQueues"
        :collapsed="collapsed"
        :filter="filter"
        :active-queue-id="activeQueueId"
        :selected-item-id="selectedItemId"
        :last-fresh="lastFresh"
        :timing-summary="timingSummary"
        :get-script="getScript"
        :get-script-name="getScriptName"
        :account-summary="accountSummary"
        :session-label="sessionLabel"
        :matches="matches"
        @toggle-all="toggleAllFold"
        @fold="toggleFold"
        @open-rules="q => revealPanel(q, undefined, 'rules')"
        @open-step="(q, row) => revealPanel(q, row, 'step')"
        @open-add="q => revealPanel(q, undefined, 'add')"
        @move-queue="(from, to, apply) => mutations.reorderQueues(from, to, apply)"
        @move-item="(q, from, to, apply) => mutations.reorderItems(q, from, to, apply)"
        @create-queue="mutations.createQueue()"
        @clear-search="search = ''"
      />

      <div
        v-if="isSmall && activeQueue && showPanelOnSmall"
        class="inspector-backdrop"
        aria-hidden="true"
        @click="showPanelOnSmall = false"
      />

      <aside v-if="activeQueue && (!isSmall || showPanelOnSmall)" class="queue-inspector">
        <div
          v-if="!isSmall"
          class="split-resizer"
          role="separator"
          aria-orientation="vertical"
          tabindex="0"
          :aria-valuemin="MIN_INSPECTOR_WIDTH"
          :aria-valuemax="MAX_INSPECTOR_WIDTH"
          :aria-valuenow="inspectorWidth ?? undefined"
          @pointerdown="startResize"
          @pointermove="moveResize"
          @pointerup="endResize"
          @pointercancel="endResize"
          @dblclick="resetInspectorWidth"
          @keydown="onResizerKeydown"
        />
        <QueueInspectorHeader
          :queue-name="activeQueue.name"
          :has-selected-row="Boolean(selectedRow)"
          :step-number="selectedIndex + 1"
          :show-step-nav="panelMode === 'step'"
          :can-prev="currentFlatIndex > 0"
          :can-next="currentFlatIndex >= 0 && currentFlatIndex < allVisibleRows.length - 1"
          :is-small="isSmall"
          @open-rules="revealPanel(activeQueue, undefined, 'rules')"
          @step="stepAcross"
          @close="showPanelOnSmall = false"
        />

        <div ref="editorBodyRef" class="editor-body">
          <QueueStepEditor
            v-if="panelMode === 'step' && selectedRow"
            :row="selectedRow"
            :step-index="selectedIndex"
            :script="getScript(selectedRow.script)"
            :script-name="getScriptName(selectedRow.script)"
            :queue-is-manual="timingSummary(activeQueue) === t('core.queue.flow.manualTrigger')"
            :users="accountOptions[selectedRow.script]?.users ?? []"
            :users-loading="accountsLoading"
            :users-failed="accountOptions[selectedRow.script]?.failed ?? false"
            :session-labels="sessionLabels"
            @replace="revealPanel(activeQueue, selectedRow, 'replace')"
            @open-rules="revealPanel(activeQueue, undefined, 'rules')"
            @retry-users="refetchAccounts()"
            @save-accounts="
              (userIds, before, after) =>
                mutations.updateItemScope(
                  activeQueue!,
                  selectedRow!,
                  { script: selectedRow!.script, userIds },
                  t('core.queue.accounts.column'),
                  before,
                  after
                )
            "
            @save-days="
              (days, before, after) =>
                mutations.updateItemDays(activeQueue!, selectedRow!, days, before, after)
            "
            @save-session="
              (session, before, after) =>
                mutations.updateItemSession(activeQueue!, selectedRow!, session, before, after)
            "
          />

          <QueueRulesEditor
            v-else-if="panelMode === 'rules'"
            :key="activeQueue.id"
            :queue="activeQueue"
            :display-time="displayTime"
            :update-info="
              (patch, field, before, after) =>
                mutations.updateQueueInfo(activeQueue!, patch, field, before, after)
            "
            :update-cycle="
              (patch, field, before, after) =>
                mutations.updateQueueCycle(activeQueue!, patch, field, before, after)
            "
            :add-time="() => mutations.addTimeSet(activeQueue!)"
            :update-time="
              (ts, patch, field, before, after) =>
                mutations.updateTimeSet(activeQueue!, ts, patch, field, before, after)
            "
            :delete-time="id => mutations.deleteTimeSet(activeQueue!, id)"
          />

          <QueueScriptPicker
            v-else
            :catalog="catalog"
            :is-replacing="panelMode === 'replace'"
            :has-items="activeQueue.items.length > 0"
            :current-name="selectedRow ? getScriptName(selectedRow.script) : undefined"
            :last-item-name="
              activeQueue.items.length ? getScriptName(activeQueue.items.at(-1)?.script) : undefined
            "
            @pick="onPickScript"
            @back="revealPanel(activeQueue, selectedRow, 'step')"
          />
        </div>

        <footer v-if="panelMode === 'step' || panelMode === 'rules'">
          <QueueDeleteButton
            type="text"
            :title="
              selectedRow ? t('core.queue.item.deleteConfirm') : t('core.queue.deleteConfirm')
            "
            :text="selectedRow ? t('core.queue.flow.deleteTask') : t('core.queue.del')"
            :confirm="onDeleteCurrent"
          />
        </footer>
      </aside>
    </div>

    <AppModal
      :open="Boolean(pendingReplace)"
      size="sm"
      :title="t('core.queue.accounts.title')"
      :subtitle="pendingReplace ? getScriptName(pendingReplace.scriptId) : ''"
      :ok-text="t('core.queue.accounts.save')"
      :ok-disabled="replaceUserIds.length === 0"
      @ok="confirmReplaceScript"
      @cancel="pendingReplace = null"
    >
      <a-checkbox-group v-model:value="replaceUserIds" class="accounts">
        <a-checkbox v-for="user in pendingReplaceUsers" :key="user.uid" :value="user.uid">
          {{ user.name }}
        </a-checkbox>
      </a-checkbox-group>
    </AppModal>
  </AppPage>
</template>

<style src="./components/queueWorkspace.css"></style>
