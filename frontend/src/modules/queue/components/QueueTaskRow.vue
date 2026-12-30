<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { HolderOutlined } from '@ant-design/icons-vue'
import type { QueueItemRow } from '../useQueueItems'
import type { QueueScriptCatalogItem } from '../useQueueScripts'
import { formatWeekdaySummary } from '../queueFormat'
import QueueTaskIcon from './QueueTaskIcon.vue'

const props = defineProps<{
  row: QueueItemRow
  index: number
  script?: QueueScriptCatalogItem
  scriptName: string
  accounts: string
  sessionLabel: string
  selected: boolean
  hit: boolean
  detailed: boolean
  fresh?: { field: string; value: string; nonce: number } | null
}>()

defineEmits<{
  open: []
  move: [delta: number]
}>()

const { t } = useI18n()
const days = computed(() => props.row.schedule?.Days ?? [])
const cycle = computed(() => formatWeekdaySummary(days.value, t))
const summary = computed(() => [props.accounts, props.sessionLabel, cycle.value].join(' · '))

const accountFieldLabel = computed(() => t('core.queue.accounts.column'))
const sessionFieldLabel = computed(() => t('bootstrap.desktopSession.actualExecutionSession'))
const daysFieldLabel = computed(() => t('core.queue.item.colDays'))

const isFresh = (field: string) => props.fresh?.field === field

// 刚改过的值做一次性短暂高亮；未选日期的提醒始终优先显示。
const note = computed(() => {
  if (!days.value.length) return t('core.queue.flow.noDaysWillSkip')
  if (
    props.fresh &&
    [accountFieldLabel.value, sessionFieldLabel.value, daysFieldLabel.value].includes(
      props.fresh.field
    )
  ) {
    return props.fresh.value
  }
  return days.value.length === 7 ? '' : cycle.value
})
</script>

<template>
  <div :data-key="row.id" class="row" :class="{ chosen: selected, hit }">
    <button
      type="button"
      class="handle"
      :aria-label="t('core.queue.flow.moveTaskAria', { name: scriptName })"
      :title="t('core.queue.flow.moveTaskTip')"
      @keydown.up.prevent="$emit('move', -1)"
      @keydown.down.prevent="$emit('move', 1)"
    >
      <HolderOutlined />
    </button>
    <button
      type="button"
      class="open-step"
      :aria-current="selected ? 'step' : undefined"
      :aria-label="`${index + 1}. ${scriptName}，${summary}`"
      :title="`${scriptName} · ${summary}`"
      @click="$emit('open')"
    >
      <span class="order">{{ index + 1 }}</span>
      <span class="row-name">
        <QueueTaskIcon :script="script" />
        <span>{{ scriptName }}</span>
      </span>
      <template v-if="detailed">
        <span
          :key="`a-${isFresh(accountFieldLabel) ? fresh?.nonce : 0}`"
          :class="{ fresh: isFresh(accountFieldLabel) }"
          :title="accounts"
        >
          {{ accounts }}
        </span>
        <span
          :key="`s-${isFresh(sessionFieldLabel) ? fresh?.nonce : 0}`"
          :class="{ fresh: isFresh(sessionFieldLabel) }"
          :title="sessionLabel"
        >
          {{ sessionLabel }}
        </span>
        <span
          :key="`c-${isFresh(daysFieldLabel) ? fresh?.nonce : 0}`"
          :class="{ fresh: isFresh(daysFieldLabel), warning: !days.length }"
          :title="cycle"
        >
          {{ cycle }}
        </span>
      </template>
      <span
        v-else
        :key="`n-${fresh?.nonce ?? 0}`"
        class="note"
        :class="{ warning: !days.length, fresh: Boolean(fresh) && days.length > 0 }"
      >
        {{ note }}
      </span>
    </button>
  </div>
</template>
