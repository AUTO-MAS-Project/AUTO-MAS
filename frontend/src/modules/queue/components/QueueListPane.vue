<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useEventListener } from '@vueuse/core'
import draggable from 'vuedraggable'
import {
  ArrowRightOutlined,
  CheckCircleFilled,
  ClockCircleOutlined,
  FlagOutlined,
  PlusOutlined,
  UndoOutlined,
} from '@ant-design/icons-vue'
import { PowerSignal } from '@/api'
import type { QueueChangeLog, QueueWorkspaceRecord } from '../useQueueWorkspace'
import type { QueueItemRow } from '../useQueueItems'
import type { QueueScriptCatalogItem } from '../useQueueScripts'
import QueueHeading from './QueueHeading.vue'
import QueueTaskRow from './QueueTaskRow.vue'

const props = defineProps<{
  queues: QueueWorkspaceRecord[]
  visibleQueues: QueueWorkspaceRecord[]
  collapsed: string[]
  detailed: boolean
  filter: string
  activeQueueId: string
  selectedItemId: string
  change: QueueChangeLog | null
  lastFresh: { key: string; field: string; value: string; nonce: number } | null
  timingSummary: (q: QueueWorkspaceRecord) => string
  getScript: (id: string | null | undefined) => QueueScriptCatalogItem | undefined
  getScriptName: (id: string | null | undefined) => string
  accountSummary: (row: QueueItemRow) => string
  sessionLabel: (session: string) => string
  matches: (text: string) => boolean
}>()

const emit = defineEmits<{
  'update:queues': [value: QueueWorkspaceRecord[]]
  'update:detailed': [value: boolean]
  toggleAll: []
  fold: [queueId: string]
  openRules: [queue: QueueWorkspaceRecord]
  openStep: [queue: QueueWorkspaceRecord, row: QueueItemRow]
  openAdd: [queue: QueueWorkspaceRecord]
  moveQueue: [from: number, to: number, apply: boolean]
  moveItem: [queue: QueueWorkspaceRecord, from: number, to: number, apply: boolean]
  createQueue: []
  clearSearch: []
  undo: []
}>()

const { t } = useI18n()
const listRef = ref<HTMLElement>()
const scrolled = ref(false)

useEventListener(listRef, 'scroll', () => {
  scrolled.value = (listRef.value?.scrollTop ?? 0) > 2
})

const hasVisibleExpanded = computed(() =>
  props.visibleQueues.some(q => !props.collapsed.includes(q.id))
)

const queueListModel = computed({
  get: () => props.queues,
  set: (value: QueueWorkspaceRecord[]) => emit('update:queues', value),
})

const showFinish = (q: QueueWorkspaceRecord) =>
  props.detailed || (q.info.AfterAccomplish ?? PowerSignal.NO_ACTION) !== PowerSignal.NO_ACTION

defineExpose({
  scrollEl: listRef,
})
</script>

<template>
  <div class="list-pane" :class="{ 'is-scrolled': scrolled }">
    <div v-if="queues.length" class="topline">
      <button
        v-if="queues.length > 1"
        type="button"
        class="link fold-all"
        @click="$emit('toggleAll')"
      >
        {{ collapsed.length ? t('core.queue.flow.expandAll') : t('core.queue.flow.collapseAll') }}
      </button>
      <div class="show-config" @click.self="$emit('update:detailed', !detailed)">
        <label for="queue-show-config">{{ t('core.queue.flow.showConfig') }}</label>
        <a-switch
          id="queue-show-config"
          size="small"
          :checked="detailed"
          :aria-label="t('core.queue.flow.showConfig')"
          @update:checked="(val: boolean) => $emit('update:detailed', val)"
        />
      </div>
    </div>

    <div
      ref="listRef"
      class="groups"
      :class="{ welcome: !queues.length, 'no-columns': !(detailed && hasVisibleExpanded) }"
    >
      <div
        v-if="queues.length && detailed && hasVisibleExpanded"
        class="columns"
        aria-hidden="true"
      >
        <span></span>
        <span>{{ t('core.queue.item.colScript') }}</span>
        <span>{{ t('core.queue.accounts.column') }}</span>
        <span>{{ t('bootstrap.desktopSession.actualExecutionSession') }}</span>
        <span>{{ t('core.queue.item.colDays') }}</span>
        <span></span>
      </div>

      <draggable
        v-if="queues.length"
        v-model="queueListModel"
        class="queue-list"
        item-key="id"
        handle=".qhandle"
        :disabled="Boolean(filter)"
        :animation="170"
        ghost-class="qghost"
        @end="(evt: any) => $emit('moveQueue', evt.oldIndex, evt.newIndex, false)"
      >
        <template #item="{ element: q, index }">
          <section
            v-show="visibleQueues.some(item => item.id === q.id)"
            :key="q.id"
            class="group"
            :aria-label="q.name"
          >
            <QueueHeading
              :queue="q"
              :time="timingSummary(q)"
              :collapsed="collapsed.includes(q.id)"
              :detailed="detailed"
              :draggable="!filter"
              :class="{
                current: activeQueueId === q.id,
                chosen: activeQueueId === q.id && !selectedItemId,
              }"
              @move="delta => $emit('moveQueue', index, index + delta, true)"
              @fold="$emit('fold', q.id)"
              @settings="$emit('openRules', q)"
              @add="$emit('openAdd', q)"
            />

            <div
              v-if="!collapsed.includes(q.id)"
              class="rail"
              :class="{ 'has-finish': showFinish(q) }"
              role="group"
              :aria-label="t('core.queue.flow.tasksOfQueue', { name: q.name })"
            >
              <draggable
                v-model="q.items"
                :group="q.id"
                item-key="id"
                handle=".handle"
                :animation="170"
                ghost-class="ghost"
                @end="(evt: any) => $emit('moveItem', q, evt.oldIndex, evt.newIndex, false)"
              >
                <template #item="{ element: row, index: rowIndex }">
                  <QueueTaskRow
                    :row="row"
                    :index="rowIndex"
                    :script="getScript(row.script)"
                    :script-name="getScriptName(row.script)"
                    :accounts="accountSummary(row)"
                    :session-label="sessionLabel(row.session)"
                    :selected="row.id === selectedItemId"
                    :hit="Boolean(filter) && matches(getScriptName(row.script))"
                    :detailed="detailed"
                    :fresh="lastFresh?.key === row.id ? lastFresh : null"
                    @move="delta => $emit('moveItem', q, rowIndex, rowIndex + delta, true)"
                    @open="$emit('openStep', q, row)"
                  />
                </template>
              </draggable>

              <button
                v-if="!q.items.length"
                type="button"
                class="first"
                @click="$emit('openAdd', q)"
              >
                <PlusOutlined /> {{ t('core.queue.flow.addFirstScript') }}
              </button>
              <button
                v-else-if="showFinish(q)"
                type="button"
                class="finish"
                :title="t('core.queue.flow.editAfterActionTip')"
                @click="$emit('openRules', q)"
              >
                <FlagOutlined />
                {{ t('core.queue.afterDone') }} ·
                {{ t(`core.queue.action.${q.info.AfterAccomplish ?? PowerSignal.NO_ACTION}`) }}
                <span class="finish-hint">{{ t('core.queue.flow.configure') }}</span>
              </button>
            </div>
          </section>
        </template>
      </draggable>

      <div v-if="!queues.length" class="start">
        <div>
          <h2>{{ t('core.queue.flow.welcomeTitle') }}</h2>
          <p>{{ t('core.queue.flow.welcomeDesc') }}</p>
          <a-button type="primary" size="large" @click="$emit('createQueue')">
            <template #icon><PlusOutlined /></template>
            {{ t('core.queue.create') }}
          </a-button>
        </div>
        <div class="example" aria-hidden="true">
          <small>{{ t('core.queue.flow.exampleLabel') }}</small>
          <div><ClockCircleOutlined /> {{ t('core.queue.flow.exampleTime') }}</div>
          <div><i>1</i> {{ t('core.queue.flow.exampleStep1') }}</div>
          <div><i>2</i> {{ t('core.queue.flow.exampleStep2') }}</div>
          <div><FlagOutlined /> {{ t('core.queue.flow.exampleEnd') }}</div>
        </div>
      </div>

      <div v-else-if="!visibleQueues.length" class="empty">
        <strong>{{ t('core.queue.flow.noMatchTitle') }}</strong>
        <p>{{ t('core.queue.flow.noMatchDesc') }}</p>
        <a-button @click="$emit('clearSearch')">{{ t('core.queue.flow.clearSearch') }}</a-button>
      </div>
    </div>

    <div v-if="change" class="feedback" role="status" aria-live="polite">
      <CheckCircleFilled :key="`${change.key}|${change.field}|${change.after}`" class="ok" />
      <span class="what">
        {{ change.queueName === change.itemName ? '' : `${change.queueName} / `
        }}{{ change.itemName }}
      </span>
      <span>{{ change.field }}</span>
      <span v-if="change.before" class="was"> {{ change.before }} <ArrowRightOutlined /> </span>
      <strong>{{ change.after }}</strong>
      <button v-if="change.undo" type="button" class="link undo" @click="$emit('undo')">
        <UndoOutlined /> {{ t('core.queue.flow.undo') }}
      </button>
    </div>
  </div>
</template>
