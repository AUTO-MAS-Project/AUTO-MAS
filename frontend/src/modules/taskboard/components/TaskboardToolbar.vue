<template>
  <div class="tb-toolbar">
    <a-input-search
      :value="keyword"
      :placeholder="t('core.taskboard.searchPlaceholder')"
      allow-clear
      style="max-width: 300px"
      @update:value="emit('update:keyword', $event)"
    />
    <span class="tb-total">{{ t('core.taskboard.total', { p0: total }) }}</span>
  </div>

  <div class="tb-chips">
    <template v-if="options.length">
      <a-tooltip :title="t('core.taskboard.summaryHint')">
        <a-checkable-tag
          class="tb-chip"
          :checked="filter === undefined"
          @change="emit('update:filter', undefined)"
        >
          <AppstoreOutlined />
          <span>{{ t('core.taskboard.summary') }}</span>
          <span class="tb-chip-count">{{ counts.active }}</span>
        </a-checkable-tag>
      </a-tooltip>
      <a-checkable-tag
        v-for="option in options"
        :key="option.key"
        class="tb-chip"
        :checked="filter === option.key"
        @change="emit('update:filter', filter === option.key ? undefined : option.key)"
      >
        <span>{{ option.name }}</span>
        <span class="tb-chip-count">{{ gameCounts[option.key] ?? 0 }}</span>
      </a-checkable-tag>
    </template>
    <span v-else class="tb-no-game">{{ t('core.taskboard.noGames') }}</span>
    <a-button type="dashed" size="small" @click="emit('edit')">
      <template #icon><PlusOutlined /></template>
      {{ t('core.taskboard.editGames') }}
    </a-button>
  </div>

  <a-tabs :active-key="tab" class="tb-tabs" @update:active-key="changeTab">
    <a-tab-pane key="active">
      <template #tab>
        <span class="tb-tab-label">
          <PlayCircleOutlined />
          <span>{{ t('core.taskboard.tabActive') }}</span>
          <span class="tb-tab-count">{{ counts.active }}</span>
        </span>
      </template>
    </a-tab-pane>
    <a-tab-pane key="done">
      <template #tab>
        <span class="tb-tab-label">
          <TrophyOutlined />
          <span>{{ t('core.taskboard.tabDone') }}</span>
          <span class="tb-tab-count">{{ counts.done }}</span>
        </span>
      </template>
    </a-tab-pane>
    <a-tab-pane key="archived">
      <template #tab>
        <span class="tb-tab-label">
          <InboxOutlined />
          <span>{{ t('core.taskboard.tabArchived') }}</span>
          <span class="tb-tab-count">{{ counts.archived }}</span>
        </span>
      </template>
    </a-tab-pane>
    <a-tab-pane key="weekly">
      <template #tab>
        <span class="tb-tab-label">
          <CalendarOutlined />
          <span>{{ t('core.taskboard.tabWeekly') }}</span>
          <span class="tb-tab-count">{{ counts.weekly }}</span>
        </span>
      </template>
    </a-tab-pane>
    <a-tab-pane key="version">
      <template #tab>
        <span class="tb-tab-label">
          <BranchesOutlined />
          <span>{{ t('core.taskboard.tabVersion') }}</span>
          <span class="tb-tab-count">{{ counts.version }}</span>
        </span>
      </template>
    </a-tab-pane>
  </a-tabs>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import {
  AppstoreOutlined,
  BranchesOutlined,
  CalendarOutlined,
  InboxOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  TrophyOutlined,
} from '@ant-design/icons-vue'
import { type TaskboardGameOption } from '@/modules/activity/public'

type TabKey = 'active' | 'done' | 'archived' | 'weekly' | 'version'

defineProps<{
  keyword: string
  total: number
  options: TaskboardGameOption[]
  filter: string | undefined
  counts: { active: number; done: number; archived: number; weekly: number; version: number }
  gameCounts: Record<string, number>
  tab: TabKey
}>()

const emit = defineEmits<{
  'update:keyword': [value: string]
  'update:filter': [value: string | undefined]
  'update:tab': [value: TabKey]
  edit: []
}>()

const { t } = useI18n()

const changeTab = (value: string | number) => emit('update:tab', value as TabKey)
</script>

<style scoped>
.tb-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 0 4px;
}

.tb-total {
  font-size: 12px;
  color: var(--ant-color-text-secondary);
}

.tb-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 16px;
  padding: 0 4px;
}

.tb-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-inline-end: 0;
  padding: 2px 10px;
  font-size: 13px;
  line-height: 22px;
}

.tb-chip:not(.ant-tag-checkable-checked) {
  background: var(--ant-color-fill-tertiary);
}

.tb-chip-count,
.tb-tab-count {
  font-size: 12px;
  opacity: 0.72;
  font-variant-numeric: tabular-nums;
}

.tb-tabs {
  margin-top: 12px;
  margin-bottom: 12px;
}

.tb-tabs :deep(.ant-tabs-nav) {
  margin-bottom: 0;
}

.tb-tab-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.tb-no-game {
  font-size: 14px;
  color: var(--ant-color-text-secondary);
}
</style>
