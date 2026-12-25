<template>
  <div v-if="narrow" class="narrow-switcher-bar">
    <a-select
      :value="activeKey"
      class="narrow-target-select"
      :aria-label="t('core.games.selectTarget')"
      @change="handleSelectChange"
    >
      <a-select-option v-for="row in rows" :key="row.uid" :value="row.uid">
        {{ targetName(row) }} ({{ countOnlineDevices(row) }}/{{ countActiveDevices(row) }})
      </a-select-option>
    </a-select>

    <button
      v-if="otherOperatingTarget"
      type="button"
      class="narrow-other-op-pill"
      @click="emit('select', otherOperatingTarget.uid)"
    >
      <LoadingOutlined />
      <span>
        {{ t('core.games.otherTargetOperating', { name: targetName(otherOperatingTarget) }) }}
      </span>
      <SwapOutlined class="swap-icon" />
    </button>
  </div>

  <!-- 拖动中切到窄屏时先隐藏侧栏，等拖动库处理完 dragend 再卸载。 -->
  <aside v-if="!narrow || dragRows" v-show="!narrow" class="target-rail">
    <div v-if="showSearch" class="rail-search-wrap">
      <a-input
        v-model:value="keyword"
        allow-clear
        :placeholder="t('core.games.searchPlaceholder')"
        :aria-label="t('core.games.searchPlaceholder')"
      >
        <template #prefix><SearchOutlined class="search-prefix-icon" /></template>
      </a-input>
    </div>

    <Draggable
      :model-value="dragRows ?? filteredRows"
      item-key="uid"
      class="rail-list"
      role="tablist"
      :aria-label="t('core.games.target')"
      :disabled="!canReorder"
      :animation="150"
      direction="vertical"
      handle=".rail-grip"
      @start="dragRows = filteredRows"
      @end="dragRows = undefined"
      @update:model-value="saveOrder"
    >
      <template #item="{ element: row }">
        <button
          type="button"
          role="tab"
          :aria-selected="row.uid === activeKey"
          :aria-keyshortcuts="canReorder ? 'Alt+ArrowUp Alt+ArrowDown' : undefined"
          class="rail-item"
          :class="{ 'rail-item--active': row.uid === activeKey }"
          @click="emit('select', row.uid)"
          @keydown.alt.up="moveTarget($event, row.uid, -1)"
          @keydown.alt.down="moveTarget($event, row.uid, 1)"
        >
          <span
            v-if="canReorder"
            class="rail-grip"
            aria-hidden="true"
            :title="t('core.comp.dragReorder')"
            @click.stop
          >
            <HolderOutlined />
          </span>
          <div class="rail-item-top">
            <span class="rail-item-icon" aria-hidden="true">
              <MobileOutlined v-if="row.type.kind === 'emulator'" />
              <DesktopOutlined v-else />
            </span>
            <span class="rail-item-name" :title="targetName(row)">{{ targetName(row) }}</span>
            <span
              class="rail-online-count"
              :class="{ 'rail-online-count--active': countOnlineDevices(row) > 0 }"
            >
              <span class="online-dot" aria-hidden="true" />
              {{ countOnlineDevices(row) }}/{{ countActiveDevices(row) }}
            </span>
          </div>

          <div class="rail-item-meta">
            <span class="rail-adapter">{{ row.type.name }}</span>
            <span
              v-if="badgeFor(row)"
              class="rail-single-badge"
              :class="`rail-single-badge--${badgeFor(row)!.tone}`"
            >
              <LoadingOutlined v-if="badgeFor(row)!.spinning" />
              {{ t(badgeFor(row)!.labelKey) }}
            </span>
            <a-tag
              v-else-if="row.document.ui?.tag?.text.trim()"
              class="rail-plugin-tag"
              :title="tagText(row)"
              :color="row.document.ui.tag.color"
            >
              {{ tagText(row) }}
            </a-tag>
          </div>
        </button>
      </template>
    </Draggable>
  </aside>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import Draggable from 'vuedraggable'
import { useI18n } from 'vue-i18n'
import {
  DesktopOutlined,
  HolderOutlined,
  LoadingOutlined,
  MobileOutlined,
  SearchOutlined,
  SwapOutlined,
} from '@ant-design/icons-vue'
import type { SelectValue } from 'ant-design-vue/es/select'
import type { GameOperation, GameRow } from '@/platform/games/games'
import {
  countActiveDevices,
  countOnlineDevices,
  filterGameTargetRows,
  getTargetPriorityBadge,
  shouldShowTargetSearch,
  type TargetPriorityBadge,
} from '../gamePresentation'

const props = defineProps<{
  rows: readonly GameRow[]
  activeKey?: string
  operationsByTarget: ReadonlyMap<string, GameOperation[]>
  narrow: boolean
}>()

const emit = defineEmits<{ select: [uid: string]; reorder: [uids: string[]] }>()

const { t, te } = useI18n()
function tagText(row: GameRow) {
  const text = row.document.ui?.tag?.text.trim() ?? ''
  const prefix = 'plugins.' + row.type.pluginName + '.'
  return text.startsWith(prefix) && te(text) ? t(text) : text
}
const keyword = ref('')

const showSearch = computed(() => shouldShowTargetSearch(props.rows.length))

watch(showSearch, visible => {
  if (!visible && keyword.value) keyword.value = ''
})

// 拖动库用起拖时的下标移动条目，松手前保持列表不变，避免刷新后移错目标。
const dragRows = shallowRef<GameRow[]>()
const filteredRows = computed(() => [
  ...filterGameTargetRows(props.rows, keyword.value, showSearch.value),
])
const canReorder = computed(
  () => !props.narrow && props.rows.length > 1 && (!showSearch.value || !keyword.value.trim())
)

const otherOperatingTarget = computed(() =>
  props.rows.find(
    row => row.uid !== props.activeKey && (props.operationsByTarget.get(row.uid)?.length ?? 0) > 0
  )
)

function handleSelectChange(value: SelectValue): void {
  if (typeof value === 'string') emit('select', value)
}

function saveOrder(rows: GameRow[]): void {
  if (!canReorder.value || rows.length !== props.rows.length) return
  if (dragRows.value?.some((row, index) => row.uid !== props.rows[index].uid)) return
  const ids = rows.map(row => row.uid)
  const movedUids = new Set(ids)
  if (movedUids.size !== ids.length || !props.rows.every(row => movedUids.has(row.uid))) return
  emit('reorder', ids)
}

function moveTarget(event: KeyboardEvent, uid: string, offset: number): void {
  if (!canReorder.value || dragRows.value) return
  event.preventDefault()
  const rows = [...props.rows]
  const from = rows.findIndex(row => row.uid === uid)
  const to = from + offset
  if (from < 0 || to < 0 || to >= rows.length) return
  const [row] = rows.splice(from, 1)
  rows.splice(to, 0, row)
  saveOrder(rows)
  const tab = event.currentTarget
  if (tab instanceof HTMLButtonElement) void nextTick(() => tab.focus())
}

function targetName(row: GameRow): string {
  return row.document.info?.name || t('core.emulator.unnamed')
}

function badgeFor(row: GameRow): TargetPriorityBadge | null {
  return getTargetPriorityBadge(row, props.operationsByTarget.get(row.uid))
}
</script>

<style scoped>
.narrow-switcher-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
  background: var(--ant-color-fill-quaternary);
}

.narrow-target-select {
  width: 248px;
  max-width: 100%;
}

.narrow-other-op-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--ant-color-primary-border);
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
  font-size: 12px;
  line-height: 20px;
  cursor: pointer;
}

.swap-icon {
  font-size: 11px;
  opacity: 0.75;
}

.target-rail {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--ant-color-border-secondary);
  background: var(--ant-color-fill-quaternary);
}

.rail-search-wrap {
  padding: 10px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

.search-prefix-icon {
  color: var(--ant-color-text-tertiary);
}

.rail-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.rail-item {
  width: 100%;
  text-align: left;
  border: 1px solid transparent;
  background: transparent;
  border-radius: var(--ant-border-radius-lg);
  padding: 9px 10px;
  cursor: pointer;
  color: var(--ant-color-text);
  transition:
    background-color 0.15s ease,
    border-color 0.15s ease;
}

.rail-item:has(.rail-grip) {
  position: relative;
  padding-left: 28px;
}

.rail-grip {
  position: absolute;
  inset: 0 auto 0 0;
  width: 26px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 16px;
  color: var(--ant-color-text-tertiary);
  cursor: grab;
}

.rail-grip:hover {
  color: var(--ant-color-primary);
}

.rail-grip:active {
  cursor: grabbing;
}

.rail-item:hover {
  background: var(--ant-color-fill-tertiary);
}

.rail-item--active {
  background: var(--ant-color-bg-container);
  border-color: var(--ant-color-primary-border);
}

html.appearance-background-custom .rail-item--active {
  background: var(--ant-color-primary-bg);
}

.rail-item-top {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rail-item-icon {
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  flex-shrink: 0;
}

.rail-item--active .rail-item-icon {
  color: var(--ant-color-primary);
}

.rail-item-name {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rail-online-count {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--ant-color-text-tertiary);
  flex-shrink: 0;
}

.online-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ant-color-text-quaternary);
}

.rail-online-count--active {
  color: var(--ant-color-success);
  font-weight: 500;
}

.rail-online-count--active .online-dot {
  background: var(--ant-color-success);
}

.rail-item-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 5px;
  padding-left: 22px;
}

.rail-adapter {
  font-size: 12px;
  color: var(--ant-color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rail-single-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
  font-size: 11px;
  line-height: 16px;
  padding: 0 6px;
  border-radius: var(--ant-border-radius-sm);
}

.rail-single-badge--processing {
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
}

.rail-single-badge--error {
  background: var(--ant-color-error-bg);
  color: var(--ant-color-error);
}

.rail-single-badge--warning {
  background: var(--ant-color-warning-bg);
  color: var(--ant-color-warning-text);
}

.rail-single-badge--success {
  background: var(--ant-color-success-bg);
  color: var(--ant-color-success);
}
.rail-plugin-tag {
  min-width: 0;
  max-width: 55%;
  margin: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
</style>
