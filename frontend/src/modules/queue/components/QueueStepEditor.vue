<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useQuery } from '@tanstack/vue-query'
import { EditOutlined } from '@ant-design/icons-vue'
import { ExecutionSessionService } from '@/api/services/ExecutionSessionService'
import { executionSessionOptionLabel } from '@/core/runtime/executionSessionOptions'
import type { TaskScopeUser } from '@/core/tasks/taskSelection'
import type { QueueItemRow } from '../useQueueItems'
import type { QueueScriptCatalogItem } from '../useQueueScripts'
import {
  WEEKDAY_ORDER,
  WEEKDAYS_ONLY,
  WEEKEND_ONLY,
  formatWeekdaySummary,
  sortWeekdays,
} from '../queueFormat'
import QueueTaskIcon from './QueueTaskIcon.vue'

const props = defineProps<{
  row: QueueItemRow
  stepIndex: number
  script?: QueueScriptCatalogItem
  scriptName: string
  queueIsManual: boolean
  users: TaskScopeUser[]
  usersLoading: boolean
  usersFailed: boolean
  sessionLabels: Record<string, string>
  disabled?: boolean
}>()

const emit = defineEmits<{
  replace: []
  openRules: []
  retryUsers: []
  saveAccounts: [userIds: string[] | null, beforeText: string, afterText: string]
  saveDays: [days: string[], beforeText: string, afterText: string]
  saveSession: [session: string, beforeText: string, afterText: string]
}>()

const { t } = useI18n()
const clearingAccounts = ref(false)

watch(
  () => [props.row.id, props.row.script],
  () => {
    clearingAccounts.value = false
  }
)

const isUnselectedScript = computed(() => !props.row.script || props.row.script === '-')
const days = computed(() => sortWeekdays(props.row.schedule?.Days ?? []))
const daySummary = computed(() => formatWeekdaySummary(days.value, t))

const sessionQuery = useQuery({
  queryKey: computed(() => ['execution-session', 'queue_item', props.row.script]),
  queryFn: () =>
    ExecutionSessionService.executionSessionOptionsApiExecutionSessionOptionsGet(
      'queue_item',
      props.row.script && props.row.script !== '-' ? props.row.script : undefined
    ),
})

const sessionOptions = computed(() =>
  (sessionQuery.data.value?.data ?? []).map(option => {
    const baseLabel =
      option.value === 'main'
        ? t('bootstrap.desktopSession.mainFallbackMainGroup')
        : option.value === 'child_session'
          ? t('bootstrap.desktopSession.title')
          : option.value === 'inherit'
            ? t('bootstrap.desktopSession.inherit')
            : option.label
    const fullLabel = executionSessionOptionLabel(baseLabel, option, t)
    return {
      value: option.value,
      label: baseLabel,
      fullLabel,
      disabled: option.disabled,
    }
  })
)
const useSessionRadio = computed(
  () =>
    sessionOptions.value.length > 0 &&
    sessionOptions.value.length <= 3 &&
    !sessionQuery.isError.value
)

const validUserIds = computed(() => new Set(props.users.map(u => u.uid)))
const selectedIds = computed(() => {
  if (clearingAccounts.value) return []
  if (props.row.userIds === null) return props.users.map(u => u.uid)
  return props.row.userIds
})
const checkedCount = computed(
  () => selectedIds.value.filter(uid => validUserIds.value.has(uid)).length
)
const missingCount = computed(() =>
  props.row.userIds === null
    ? 0
    : props.row.userIds.filter(uid => !validUserIds.value.has(uid)).length
)
const allChecked = computed(
  () =>
    props.users.length > 0 && checkedCount.value === props.users.length && !clearingAccounts.value
)

function describeAccounts(ids: string[] | null): string {
  if (ids === null) return t('core.queue.accounts.all')
  if (ids.length === 1) {
    return (
      props.users.find(u => u.uid === ids[0])?.name ||
      t('core.queue.flow.accountCount', { count: 1 })
    )
  }
  return t('core.queue.flow.accountCount', { count: ids.length })
}

function applyAccountSelection(nextIds: string[]) {
  if (props.disabled || props.usersFailed || !props.users.length) return
  if (nextIds.length === 0) {
    // 空选择仅用于重选提示，不覆盖后端原设置（也不把 null 误认为全选）
    clearingAccounts.value = true
    return
  }
  clearingAccounts.value = false
  const ordered = props.users.map(u => u.uid).filter(uid => nextIds.includes(uid))
  const value: string[] | null = ordered.length === props.users.length ? null : ordered
  const prev = props.row.userIds
  const same =
    prev === value ||
    (Array.isArray(prev) &&
      Array.isArray(value) &&
      prev.length === value.length &&
      prev.every((uid, idx) => uid === value[idx]))
  if (same) return
  emit('saveAccounts', value, describeAccounts(prev), describeAccounts(value))
}

function restoreAccounts() {
  clearingAccounts.value = false
}

function commitDays(nextDays: string[]) {
  const before = formatWeekdaySummary(days.value, t)
  const after = formatWeekdaySummary(nextDays, t)
  if (before === after && sortWeekdays(nextDays).join(',') === days.value.join(',')) return
  emit('saveDays', nextDays, before, after)
}

function toggleDay(day: string) {
  if (props.disabled) return
  const next = days.value.includes(day as (typeof WEEKDAY_ORDER)[number])
    ? days.value.filter(item => item !== day)
    : [...days.value, day]
  commitDays(next)
}

function onSessionChange(next: string) {
  if (props.disabled || next === props.row.session) return
  const before = props.sessionLabels[props.row.session] ?? props.row.session
  const after = props.sessionLabels[next] ?? next
  emit('saveSession', next, before, after)
}

const shortDayKeys = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const shortDayFallback = (day: string, index: number) =>
  t(`core.queue.flow.dayShort.${shortDayKeys[index]}`) || t(`core.queue.time.${day}`)
</script>

<template>
  <div class="step-editor">
    <div class="detail-title">
      <QueueTaskIcon :script="script" />
      <div class="task-heading">
        <h2>{{ scriptName }}</h2>
        <a-button
          v-if="stepIndex === 0 && queueIsManual"
          type="link"
          size="small"
          @click="$emit('openRules')"
        >
          {{ t('core.queue.flow.setStartTime') }}
        </a-button>
        <span v-else-if="script && script.typeLabel !== scriptName" class="context">
          {{ script.typeLabel }}
        </span>
      </div>
      <a-button type="link" size="small" :disabled="disabled" @click="$emit('replace')">
        <EditOutlined /> {{ t('core.queue.flow.replaceScript') }}
      </a-button>
    </div>

    <div class="field">
      <div class="account-heading">
        <h4>
          <span>{{ t('core.queue.accounts.title') }}</span>
          <span v-if="!isUnselectedScript && users.length" class="account-ratio">
            {{ checkedCount }} / {{ users.length }}
            <template v-if="row.userIds === null && !clearingAccounts">
              · {{ t('core.queue.flow.includesNewAccounts') }}
            </template>
          </span>
        </h4>
        <div
          v-if="!isUnselectedScript && users.length && !usersFailed && !allChecked"
          class="account-actions"
        >
          <a-button
            type="link"
            size="small"
            :disabled="disabled"
            :title="t('core.queue.flow.selectAllTip')"
            @click="applyAccountSelection(users.map(u => u.uid))"
          >
            {{ t('core.queue.flow.selectAll') }}
          </a-button>
        </div>
      </div>

      <p v-if="isUnselectedScript" class="context">{{ t('core.queue.flow.pickScriptFirst') }}</p>
      <a-alert
        v-else-if="usersFailed"
        type="warning"
        show-icon
        :message="t('core.queue.accounts.loadFailed')"
      >
        <template #action>
          <a-button size="small" type="text" :loading="usersLoading" @click="$emit('retryUsers')">
            {{ t('core.common.retry') }}
          </a-button>
        </template>
      </a-alert>
      <a-spin v-else-if="usersLoading && !users.length" size="small" />
      <p v-else-if="!users.length" class="context">{{ t('core.queue.accounts.empty') }}</p>
      <a-checkbox-group
        v-else
        class="accounts"
        :value="selectedIds"
        :disabled="disabled"
        :aria-label="t('core.queue.accounts.title')"
        @change="(value: unknown) => applyAccountSelection(value as string[])"
      >
        <a-checkbox v-for="user in users" :key="user.uid" :value="user.uid">
          {{ user.name }}
          <span v-if="!user.enabled" class="account-disabled">
            {{ t('core.queue.accounts.disabled') }}
          </span>
        </a-checkbox>
      </a-checkbox-group>

      <a-alert
        v-if="clearingAccounts"
        type="warning"
        show-icon
        class="account-warning"
        role="status"
        :message="t('core.queue.flow.atLeastOneAccount')"
      >
        <template #action>
          <a-button type="link" size="small" @click="restoreAccounts">{{
            t('core.queue.flow.restore')
          }}</a-button>
        </template>
      </a-alert>
      <a-alert
        v-else-if="!usersFailed && !usersLoading && missingCount"
        type="warning"
        show-icon
        class="account-warning"
        :message="t('core.queue.accounts.missing', { count: missingCount })"
      />
    </div>

    <div class="field">
      <div class="cycle-heading">
        <h4>{{ t('core.queue.item.colDays') }}</h4>
        <div class="shortcuts">
          <a-button
            type="link"
            size="small"
            :disabled="disabled"
            @click="commitDays(WEEKDAY_ORDER)"
          >
            {{ t('core.queue.flow.everyDay') }}
          </a-button>
          <a-button
            type="link"
            size="small"
            :disabled="disabled"
            @click="commitDays(WEEKDAYS_ONLY)"
          >
            {{ t('core.queue.flow.weekdays') }}
          </a-button>
          <a-button type="link" size="small" :disabled="disabled" @click="commitDays(WEEKEND_ONLY)">
            {{ t('core.queue.flow.weekend') }}
          </a-button>
        </div>
      </div>
      <p class="context">{{ t('core.queue.calendar.taskHint') }}</p>
      <div class="week" role="group" :aria-label="`${t('core.queue.item.colDays')}，${daySummary}`">
        <button
          v-for="(day, index) in WEEKDAY_ORDER"
          :key="day"
          type="button"
          :disabled="disabled"
          :aria-pressed="days.includes(day)"
          @click="toggleDay(day)"
        >
          {{ shortDayFallback(day, index) }}
        </button>
      </div>
      <a-alert
        v-if="!days.length"
        type="warning"
        show-icon
        :message="t('core.queue.flow.noDaysWarning')"
      />
    </div>

    <div class="field">
      <h4>
        <span>{{ t('bootstrap.desktopSession.actualExecutionSession') }}</span>
      </h4>
      <a-radio-group
        v-if="useSessionRadio"
        class="session"
        :value="row.session"
        :disabled="disabled || sessionQuery.isPending.value"
        :aria-label="t('bootstrap.desktopSession.actualExecutionSession')"
        @change="(e: any) => onSessionChange(e.target.value)"
      >
        <a-radio-button
          v-for="option in sessionOptions"
          :key="option.value"
          :value="option.value"
          :disabled="option.disabled"
          :title="option.fullLabel"
        >
          {{ option.label }}
        </a-radio-button>
      </a-radio-group>
      <a-select
        v-else
        :aria-label="t('bootstrap.desktopSession.actualExecutionSession')"
        :value="row.session"
        :options="
          sessionOptions.map(o => ({ value: o.value, label: o.fullLabel, disabled: o.disabled }))
        "
        :loading="sessionQuery.isPending.value"
        :disabled="disabled || sessionQuery.isPending.value"
        :status="sessionQuery.isError.value ? 'error' : undefined"
        size="large"
        style="width: 100%"
        @change="(val: string) => onSessionChange(val)"
      />
    </div>
  </div>
</template>
