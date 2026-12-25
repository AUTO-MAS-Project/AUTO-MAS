<template>
  <div class="target-workspace" :class="{ 'target-workspace--narrow': narrow }">
    <GameTargetHeader :game="game" @create-instance="creating = true">
      <template #operations>
        <a-button
          v-for="item in activeOperations.filter(op => op.cancellable)"
          :key="`${item.configUid}.${item.group}.${item.field}`"
          danger
          :aria-description="t('core.games.operationRunning')"
          :loading="item.cancelling"
          @click="emit('cancel', item)"
        >
          {{ t('core.games.cancel') }}
        </a-button>
      </template>
    </GameTargetHeader>

    <section class="devices-panel app-page-section" :aria-label="t('core.emulator.deviceList')">
      <a-table
        :columns="deviceColumns"
        :data-source="devices"
        row-key="uid"
        :pagination="false"
        :scroll="{ x: '100%' }"
        :size="narrow ? 'small' : 'middle'"
        :row-expandable="hasDeviceDetails"
      >
        <template #expandIcon="{ expanded, expandable, record, onExpand }">
          <button
            v-if="expandable"
            type="button"
            class="device-chevron"
            :aria-label="deviceName(record.document)"
            :aria-expanded="expanded"
            @click.stop="onExpand(record, $event)"
          >
            <DownOutlined v-if="expanded" />
            <RightOutlined v-else />
          </button>
        </template>
        <template v-if="devices.some(hasDeviceDetails)" #expandedRowRender="{ record }">
          <DeviceConfigDetails :device="record" :narrow="narrow" />
        </template>
        <template #emptyText>
          <NoData :description="t('core.emulator.noDevice')" size="sm" />
        </template>
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'">
            <div class="cell-line">
              <span class="cell-text device-name" :title="deviceName(record.document)">
                {{ deviceName(record.document) }}
              </span>
              <span
                v-if="
                  record.document.info &&
                  'index' in record.document.info &&
                  record.document.info.index !== null &&
                  record.document.info.index !== undefined
                "
                class="native-index"
              >
                #{{ record.document.info.index }}
              </span>
            </div>
          </template>
          <template v-else-if="column.key === 'status'">
            <div class="status-line">
              <StatusChip
                :tone="deviceStatusTone(record.document)"
                :title="statusLabel(record.document)"
              >
                <span class="cell-text">{{ statusLabel(record.document) }}</span>
              </StatusChip>
              <a-tooltip
                v-if="record.document.ui?.recovery_pending"
                :title="`${t('core.games.recoveryShort')} · ${t('core.games.recoveryHint')}`"
                :trigger="['hover', 'focus']"
              >
                <StatusChip tone="warning" :dot="false" tabindex="0">
                  <span class="cell-text">{{ t('core.games.recoveryShort') }}</span>
                </StatusChip>
              </a-tooltip>
            </div>
          </template>
          <template v-else-if="column.key === 'adb'">
            <div class="cell-line">
              <span
                class="cell-text adb-text"
                :title="record.document.info?.adb_address || undefined"
              >
                {{ record.document.info?.adb_address || '—' }}
              </span>
            </div>
          </template>
          <template v-else-if="column.key === 'usage'">
            <div class="cell-line" :class="{ 'usage-text': record.document.ui?.usage }">
              <span v-if="record.document.ui?.usage" class="usage-dot" aria-hidden="true" />
              <span
                class="cell-text"
                :class="{ 'muted-text': !record.document.ui?.usage }"
                :title="usageLabel(record.document)"
              >
                {{ usageLabel(record.document) }}
              </span>
            </div>
          </template>
          <template v-else-if="column.key === 'actions'">
            <DeviceActions
              :game="game"
              :device="record"
              @edit="kind => (deviceEditing = { uid: record.uid, kind })"
            />
          </template>
        </template>
      </a-table>
    </section>

    <GameActions
      v-if="buttons.length || wheel"
      :title="actionTitle"
      :buttons="buttons"
      :mount="wheel"
      :game="game"
      :editor="editor"
      :refresh="refresh"
      @run="run"
    />

    <GameEditor
      v-for="group in configGroups"
      :key="group.name"
      :group="group.name"
      :actions="group.actions"
      :open="true"
      :row="game"
      :types="[]"
      @action="run"
      @dirty-change="(uid, dirty) => markDirty(uid, group.name, dirty)"
    />

    <DeviceSettings
      v-if="deviceEditing && editingDevice"
      :open="true"
      :game="game"
      :device="editingDevice"
      :kind="deviceEditing.kind"
      @close="deviceEditing = undefined"
    />
    <CreateInstance v-if="creating" :open="true" :game="game" @close="creating = false" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { DownOutlined, RightOutlined } from '@ant-design/icons-vue'
import { NoData, StatusChip } from '@/shared/ui'
import type { DeviceStatus } from '@/api'
import type { GameDevice, GameDeviceRow, GameOperation, GameRow } from '@/platform/games/games'
import { gameDevices } from '@/platform/games/games'
import { deviceReadOnlyFields, deviceStatusTone } from '../gamePresentation'
import CreateInstance from './CreateInstance.vue'
import DeviceActions from './DeviceActions.vue'
import DeviceConfigDetails from './DeviceConfigDetails.vue'
import DeviceSettings from './DeviceSettings.vue'
import GameEditor from './GameEditor.vue'
import GameTargetHeader from './GameTargetHeader.vue'
import GameActions from './GameActions.vue'
import { useGameActions } from '../useGameActions'

const props = withDefaults(
  defineProps<{
    game: GameRow
    activeOperations?: readonly GameOperation[]
    narrow?: boolean
  }>(),
  { activeOperations: () => [], narrow: false }
)
const emit = defineEmits<{
  cancel: [field: GameOperation]
  dirtyChange: [uid: string, dirty: boolean]
}>()
const { t } = useI18n()
const creating = ref(false)
const { configGroups, buttons, actionTitle, editor, wheel, run, refresh } = useGameActions(
  () => props.game
)
const dirtyGroups = new Set<string>()
function markDirty(uid: string, name: string, dirty: boolean) {
  if (dirty) dirtyGroups.add(name)
  else dirtyGroups.delete(name)
  emit('dirtyChange', uid, dirtyGroups.size > 0)
}
const deviceEditing = ref<{ uid: string; kind: 'settings' | 'connection' }>()

const devices = computed(() => gameDevices(props.game))
const editingDevice = computed(() =>
  devices.value.find(device => device.uid === deviceEditing.value?.uid)
)
const hasDeviceDetails = (device: GameDeviceRow) => deviceReadOnlyFields(device).length > 0
watch(
  () => props.game.uid,
  () => {
    deviceEditing.value = undefined
  }
)

const statusLabels = computed<Record<DeviceStatus, string>>(() => ({
  0: t('core.games.states.0'),
  1: t('core.games.states.1'),
  2: t('core.games.states.2'),
  3: t('core.games.states.3'),
  4: t('core.games.states.4'),
  5: t('core.games.states.5'),
  6: t('core.games.states.6'),
  7: t('core.games.states.7'),
  10: t('core.games.states.10'),
}))

const deviceColumns = computed(() => [
  { title: t('core.games.device'), key: 'name', className: 'device-name-column' },
  { title: t('core.games.status'), key: 'status', className: 'device-status-column' },
  ...(props.game.type.kind === 'emulator'
    ? [{ title: t('core.emulator.colAdb'), key: 'adb', className: 'device-adb-column' }]
    : []),
  { title: t('core.games.usage'), key: 'usage', className: 'device-usage-column' },
  { title: t('core.games.actions'), key: 'actions', className: 'device-actions-column' },
])

function deviceName(device: GameDevice) {
  return device.info?.name || t('core.emulator.unnamed')
}

function usageLabel(device: GameDevice) {
  return device.ui?.usage || t('core.games.available')
}

function statusLabel(device: GameDevice) {
  return statusLabels.value[device.info?.status ?? 10]
}
</script>

<style scoped>
.target-workspace {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 18px;
  gap: 14px;
}

.target-workspace--narrow {
  padding: 14px;
}

.devices-panel {
  flex-shrink: 0;
  min-width: 0;
  overflow: clip;
}

.devices-panel :deep(.ant-table .ant-table-tbody > tr:last-child > td.ant-table-cell) {
  border-bottom: 0;
}

.device-chevron {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  vertical-align: middle;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--ant-color-text-secondary);
  font-size: 11px;
  cursor: pointer;
}

.device-chevron:hover {
  color: var(--ant-color-primary);
}

.devices-panel :deep(.ant-table-thead > tr > th),
.devices-panel :deep(.ant-table-row > td) {
  text-align: center;
}

.devices-panel :deep(th.ant-table-cell) {
  white-space: nowrap;
}

.devices-panel :deep(.device-name-column),
.devices-panel :deep(.device-adb-column) {
  min-width: 8em;
}

.devices-panel :deep(.device-status-column) {
  min-width: 6em;
}

.devices-panel :deep(.device-usage-column) {
  min-width: 7em;
}

.devices-panel :deep(.device-actions-column) {
  width: 160px;
  min-width: 160px;
}

/* 让文字参与表格自然列宽计算，空间不足时只收缩文字，保留实例编号和状态标记。 */
.cell-line,
.status-line {
  display: grid;
  grid-auto-flow: column;
  align-items: center;
  justify-content: center;
}

.cell-line {
  grid-template-columns: minmax(0, max-content);
  grid-auto-columns: max-content;
}

.status-line {
  grid-auto-columns: minmax(4em, max-content);
  justify-items: center;
  gap: 4px;
}

.cell-text {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.device-name {
  font-weight: 500;
  color: var(--ant-color-text);
}

.native-index {
  margin-inline-start: 5px;
  font-size: 12px;
  font-family: var(--font-monospace);
  color: var(--ant-color-text-tertiary);
}

.adb-text {
  font-family: var(--font-monospace);
  font-size: 12px;
  color: var(--ant-color-text-secondary);
}

.usage-text {
  grid-template-columns: 6px minmax(0, max-content);
  gap: 6px;
  color: var(--ant-color-text);
}

.usage-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ant-color-primary);
}

.muted-text {
  color: var(--ant-color-text-tertiary);
}
</style>
