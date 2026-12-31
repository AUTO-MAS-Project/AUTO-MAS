<template>
  <AppPage layout="fill" class="emulator-page">
    <PageHeader :title="t('core.games.title')">
      <template #meta>
        <DocLink :url="MAS_DOC_URLS.emulator" />
      </template>
      <template #actions>
        <a-space size="middle">
          <a-button size="large" :loading="searching" @click="search">
            <template #icon><SearchOutlined /></template>
            {{ t('core.games.discover') }}
          </a-button>
          <a-button
            type="primary"
            size="large"
            :disabled="!api.types.value.length"
            @click="editorOpen = true"
          >
            <template #icon><PlusOutlined /></template>
            {{ t('core.games.add') }}
          </a-button>
        </a-space>
      </template>
    </PageHeader>

    <ApiRetryAlert
      :error="api.error.value ? String(api.error.value) : null"
      :loading="api.loading.value"
      class="games-error"
      @retry="api.prepare"
    />

    <div v-if="api.rows.value.length" class="games-kpi-strip">
      <div class="games-kpi-card">
        <span class="games-kpi-label">{{ t('bootstrap.uiEnhance.gamesConfigs') }}</span>
        <span class="games-kpi-value">{{ gamesSummary.configs }}</span>
      </div>
      <div class="games-kpi-card">
        <span class="games-kpi-label">{{ t('bootstrap.uiEnhance.gamesOnline') }}</span>
        <span
          class="games-kpi-value"
          :class="{ 'games-kpi-value--success': gamesSummary.online > 0 }"
        >
          {{ gamesSummary.online }}/{{ gamesSummary.total }}
        </span>
      </div>
      <div class="games-kpi-card">
        <span class="games-kpi-label">{{ t('bootstrap.uiEnhance.gamesRunning') }}</span>
        <span
          class="games-kpi-value"
          :class="{ 'games-kpi-value--primary': gamesSummary.activeOps > 0 }"
        >
          {{ gamesSummary.activeOps }}
        </span>
      </div>
    </div>

    <StateView
      :loading="api.loading.value"
      :empty="!api.rows.value.length"
      :empty-description="t('core.games.empty')"
      empty-size="lg"
      :min-height="320"
      overlay-loading
      class="games-state"
    >
      <template #empty-action>
        <a-space wrap size="middle">
          <a-button size="large" :loading="searching" @click="search">
            <template #icon><SearchOutlined /></template>
            {{ t('core.games.discover') }}
          </a-button>
          <a-button
            type="primary"
            size="large"
            :disabled="!api.types.value.length"
            @click="editorOpen = true"
          >
            <template #icon><PlusOutlined /></template>
            {{ t('core.games.add') }}
          </a-button>
        </a-space>
      </template>

      <div ref="shellHostRef" class="games-shell-host">
        <PageSurface
          :scrollable="false"
          padding="none"
          class="emulator-tabs games-shell"
          :class="{ 'games-shell--narrow': isNarrow }"
        >
          <GameTargetRail
            :rows="orderedRows"
            :active-key="activeKey"
            :operations-by-target="operationsByTarget"
            :narrow="isNarrow"
            @select="selectTarget"
            @reorder="targetOrder = $event"
          />
          <GameTargetPanel
            v-if="activeRow"
            :key="activeRow.uid"
            :game="activeRow"
            :active-operations="activeRowOperations"
            :narrow="isNarrow"
            @cancel="cancel"
            @dirty-change="setEditorDirty"
          />
        </PageSurface>
      </div>
    </StateView>

    <GameEditor
      v-if="editorOpen"
      :open="true"
      :types="api.types.value"
      @created="uid => void selectTarget(uid)"
      @close="editorOpen = false"
    />
    <AppModal
      :open="foundOpen"
      size="md"
      :title="t('core.games.discoveryResults')"
      footer="none"
      @cancel="foundOpen = false"
    >
      <a-list :data-source="found">
        <template #renderItem="{ item }">
          <a-list-item>
            <a-list-item-meta :title="item.name" :description="item.path" />
            <a-button :loading="importing === item.uid" @click="importFound(item.uid)">
              {{ t('core.games.import') }}
            </a-button>
          </a-list-item>
        </template>
        <template #emptyText>
          <NoData :description="t('core.games.noDiscovery')" size="sm" />
        </template>
      </a-list>
    </AppModal>
  </AppPage>
</template>

<script setup lang="ts">
import type { GameOperation } from '@/core/games/games'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useLocalStorage } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { PlusOutlined, SearchOutlined } from '@ant-design/icons-vue'
import ApiRetryAlert from '@/shared/ui/ApiRetryAlert.vue'
import DocLink from '@/core/ui/DocLink.vue'
import { AppModal, AppPage, NoData, PageHeader, PageSurface, StateView } from '@/shared/ui'
import { useGamesApi } from '@/core/games/useGamesApi'
import { useGameTriggers } from '@/core/games/useGameTriggers'
import { useConfirm } from '@/shared/composables/useConfirm'
import { MAS_DOC_URLS } from '@/core/runtime/openExternal'
import { useGameAutoRefresh } from './useGameAutoRefresh'
import { countActiveDevices, countOnlineDevices } from './gamePresentation'
import GameEditor from './components/GameEditor.vue'
import GameTargetPanel from './components/GameTargetPanel.vue'
import GameTargetRail from './components/GameTargetRail.vue'

/** 低于此内容宽度（对应主窗口约 1144px）时左栏自动收起为顶部切换栏。 */
const NARROW_LAYOUT_BREAKPOINT = 920

const { t } = useI18n()
const { confirm } = useConfirm()
const api = useGamesApi()
// 只保存管理页的显示偏好，目标配置继续由宿主提供。
let orderStorageErrorShown = false
const targetOrder = useLocalStorage<string[]>('auto-mas.games.target-order', [], {
  flush: 'sync',
  onError: () => {
    if (orderStorageErrorShown) return
    orderStorageErrorShown = true
    message.error(t('core.games.orderStorageFailed'))
  },
})
const orderedRows = computed(() => {
  const order = Array.isArray(targetOrder.value) ? targetOrder.value : []
  const positions = new Map(order.map((uid, index) => [uid, index]))
  // 同一轮出现多个新目标时，按宿主返回的相对顺序追加。
  return [...api.rows.value].sort(
    (left, right) =>
      (positions.get(left.uid) ?? order.length) - (positions.get(right.uid) ?? order.length)
  )
})
const operations = useGameTriggers()
const activeKey = ref<string>()
const operationsByTarget = useGameAutoRefresh(api.rows, activeKey)
const dirtyTargetUid = ref<string | null>(null)
const switchingTarget = ref(false)
const editorOpen = ref(false)
const searching = ref(false)
const foundOpen = ref(false)
const importing = ref('')
const found = ref<{ uid: string; name: string; path: string }[]>([])
const shellHostRef = ref<HTMLElement | null>(null)
const isNarrow = ref(false)

let resizeObserver: ResizeObserver | null = null

watch(shellHostRef, host => {
  resizeObserver?.disconnect()
  resizeObserver = null
  if (!host) return
  const updateWidth = (width: number) => {
    if (width > 0) isNarrow.value = width < NARROW_LAYOUT_BREAKPOINT
  }
  updateWidth(host.clientWidth)
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(entries => {
      const width = entries[0]?.contentRect.width ?? host.clientWidth
      updateWidth(width)
    })
    resizeObserver.observe(host)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
})

const activeRow = computed(() => api.rows.value.find(row => row.uid === activeKey.value))
const isActiveEditorDirty = computed(() =>
  Boolean(activeKey.value && dirtyTargetUid.value === activeKey.value)
)

function setEditorDirty(uid: string, dirty: boolean): void {
  if (dirty) {
    dirtyTargetUid.value = uid
  } else if (dirtyTargetUid.value === uid) {
    dirtyTargetUid.value = null
  }
}

async function selectTarget(uid: string): Promise<void> {
  if (!uid || uid === activeKey.value || switchingTarget.value) return
  if (isActiveEditorDirty.value) {
    switchingTarget.value = true
    try {
      const confirmed = await confirm({
        tone: 'warning',
        title: t('core.games.discard'),
      })
      if (!confirmed) return
    } finally {
      switchingTarget.value = false
    }
  }
  if (!api.rows.value.some(row => row.uid === uid)) return
  dirtyTargetUid.value = null
  activeKey.value = uid
}

const activeRowOperations = computed(() =>
  activeRow.value ? (operationsByTarget.value.get(activeRow.value.uid) ?? []) : []
)

const gamesSummary = computed(() => {
  let online = 0
  let total = 0
  let activeOps = 0
  for (const row of api.rows.value) {
    activeOps += operationsByTarget.value.get(row.uid)?.length ?? 0
    total += countActiveDevices(row)
    online += countOnlineDevices(row)
  }
  return { configs: api.rows.value.length, online, total, activeOps }
})

watch(
  orderedRows,
  rows => {
    if (dirtyTargetUid.value && !rows.some(row => row.uid === dirtyTargetUid.value)) {
      dirtyTargetUid.value = null
    }
    if (!rows.some(row => row.uid === activeKey.value)) activeKey.value = rows[0]?.uid
  },
  { immediate: true }
)

async function search() {
  searching.value = true
  try {
    const response = await api.search()
    found.value = Object.entries(response.data ?? {}).map(([uid, item]) => ({
      uid,
      name: typeof item.name === 'string' ? item.name : '',
      path: typeof item.path === 'string' ? item.path : '',
    }))
    foundOpen.value = true
  } catch (error) {
    message.error(String(error))
  } finally {
    searching.value = false
  }
}

async function importFound(uid: string) {
  importing.value = uid
  try {
    const response = await api.importFound(uid)
    const createdUid = response.order?.[0]?.uid
    if (createdUid && !isActiveEditorDirty.value) activeKey.value = createdUid
    found.value = found.value.filter(item => item.uid !== uid)
    if (!found.value.length) foundOpen.value = false
  } catch (error) {
    message.error(String(error))
  } finally {
    importing.value = ''
  }
}

async function cancel(field: GameOperation) {
  try {
    await operations.cancel(field)
  } catch (error) {
    message.error(String(error))
  }
}
</script>

<style scoped>
.games-error {
  margin-bottom: 12px;
}

.games-kpi-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 12px;
  flex-shrink: 0;
}

.games-kpi-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--app-radius-card, 12px);
  border: 1px solid var(--app-page-surface-border-color, var(--app-border));
  background: var(--app-appearance-surface-bg, var(--app-surface-panel));
  box-shadow: var(--app-shadow-card);
}

.games-kpi-label {
  font-size: 12.5px;
  color: var(--ant-color-text-secondary);
}

.games-kpi-value {
  font-size: 17px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--ant-color-text);
}

.games-kpi-value--success {
  color: var(--app-success-text, var(--ant-color-success));
}

.games-kpi-value--primary {
  color: var(--app-primary-text, var(--ant-color-primary));
}

@media (max-width: 640px) {
  .games-kpi-strip {
    grid-template-columns: 1fr;
  }
}

.games-state {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.games-shell-host {
  flex: 1;
  min-height: 0;
  display: flex;
}

.games-shell {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 248px minmax(0, 1fr);
  overflow: hidden;
}

.games-shell--narrow {
  display: flex;
  flex-direction: column;
}
</style>
