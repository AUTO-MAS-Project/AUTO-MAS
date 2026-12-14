<template>
  <!-- 固定轨道：电源位、第二操作位、更多。状态切换只换按钮内容，不改变各按钮的位置与宽度。 -->
  <div v-if="hasAnyAction" class="device-actions" :class="{ 'device-actions--narrow': narrow }">
    <template v-for="(action, index) in slotActions" :key="index">
      <a-button
        v-if="action"
        :type="action === 'open' ? 'primary' : 'default'"
        :ghost="action === 'open'"
        :danger="action === 'close'"
        class="slot-btn"
        :aria-label="label(action)"
        :title="label(action)"
        :loading="running(action)"
        :disabled="!canRun(action)"
        @click="operate(action)"
      >
        <template #icon>
          <PlayCircleOutlined v-if="action === 'open'" />
          <PoweroffOutlined v-else-if="action === 'close'" />
          <EyeOutlined v-else />
        </template>
        <span class="slot-label">{{ label(action) }}</span>
      </a-button>
      <span v-else class="slot-empty" aria-hidden="true" />
    </template>

    <a-dropdown v-if="moreActions.length">
      <a-tooltip :title="runningMenuAction ? label(runningMenuAction) : undefined">
        <a-button class="more-btn" :aria-label="moreLabel" :loading="!!runningMenuAction">
          <span v-if="!narrow" class="slot-label">{{ t('core.games.more') }}</span>
          <DownOutlined v-if="!runningMenuAction" />
        </a-button>
      </a-tooltip>
      <template #overlay>
        <a-menu @click="menuAction">
          <a-menu-item
            v-for="action in moreActions"
            :key="action"
            :danger="action === 'delete_instance'"
            :disabled="!canRun(action)"
          >
            <LoadingOutlined v-if="running(action)" />
            {{ label(action) }}
          </a-menu-item>
        </a-menu>
      </template>
    </a-dropdown>
    <span v-else class="slot-empty slot-empty--more" aria-hidden="true" />
  </div>
  <span v-else class="no-action-placeholder">—</span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { useConfirm } from '@/composables/useConfirm'
import {
  DownOutlined,
  EyeOutlined,
  LoadingOutlined,
  PlayCircleOutlined,
  PoweroffOutlined,
} from '@ant-design/icons-vue'
import type { GameRow, GameDeviceRow } from '@/types/games'
import { gameActionHint } from '@/types/games'
import { useGameTriggers } from '@/composables/useGameTriggers'
import { useGamesApi } from '@/composables/useGamesApi'
import { resolveEditableDeviceTarget } from '../gamePresentation'

const props = withDefaults(
  defineProps<{ game: GameRow; device: GameDeviceRow; narrow?: boolean }>(),
  { narrow: false }
)
const emit = defineEmits<{ edit: [kind: 'settings' | 'connection'] }>()
const { t } = useI18n()
const { confirm } = useConfirm()
const operations = useGameTriggers()
const api = useGamesApi()
const primaryActions = ['open', 'close', 'show'] as const
const instanceActions = [
  'hide',
  'minimize',
  'maximize',
  'open_store',
  'install_app',
  'delete_instance',
] as const
const editActions = ['settings', 'connection'] as const
type PrimaryAction = (typeof primaryActions)[number]
type InstanceAction = PrimaryAction | (typeof instanceActions)[number]
type EditAction = (typeof editActions)[number]
type Action = InstanceAction | EditAction

/**
 * 两个固定按钮位，每个操作都有固定归属：第一位放启动或显示（后端保证两者互斥），
 * 第二位固定放关闭。设备状态变化时同一操作不会换位置。
 * 位置不存在时留空，不渲染伪造的禁用按钮（后端区分隐藏与禁用）。
 */
const slotActions = computed<(PrimaryAction | null)[]>(() => [
  shown('open') ? 'open' : shown('show') ? 'show' : null,
  shown('close') ? 'close' : null,
])
// 适配器若同时给出启动与显示，未占到按钮位的那个落进“更多”，不会被吞掉。
const moreActions = computed<Action[]>(() => [
  ...primaryActions.filter(action => shown(action) && !slotActions.value.includes(action)),
  ...[...instanceActions, ...editActions].filter(shown),
])
const runningMenuAction = computed(() => instanceActions.find(running))
const hasAnyAction = computed(() => primaryActions.some(shown) || moreActions.value.length > 0)
const moreLabel = computed(() =>
  runningMenuAction.value
    ? `${t('core.games.more')} · ${label(runningMenuAction.value)}`
    : t('core.games.more')
)

function hint(action: Action) {
  return gameActionHint(props.game, props.device.uid, action)
}
function running(action: Action) {
  return hint(action)?.state === 'busy'
}
function label(action: Action) {
  const key = {
    install_app: 'installApp',
    delete_instance: 'deleteInstance',
  }
  return t(`core.games.${action in key ? key[action as keyof typeof key] : action}`)
}
function shown(action: Action) {
  return hint(action) !== undefined
}
function canRun(action: Action) {
  return hint(action)?.editable === true
}

async function operate(action: InstanceAction) {
  if (!canRun(action)) return
  try {
    await operations.run(props.game, props.device.uid, action)
  } catch (error) {
    message.error(String(error))
  }
}
async function install() {
  if (!canRun('install_app')) return
  try {
    const paths = await window.electronAPI.selectFile([{ name: 'APK', extensions: ['apk'] }])
    if (!paths?.[0] || !canRun('install_app')) return
    await api.updateDevice(props.game, props.device.uid, { installation: { path: paths[0] } })
    await operate('install_app')
  } catch (error) {
    message.error(String(error))
  }
}
function menuAction({ key }: { key: string | number }) {
  const action = moreActions.value.find(action => action === key)
  if (!action || !canRun(action)) return
  if (action === 'settings' || action === 'connection') {
    emit('edit', action)
    return
  }
  if (action === 'install_app') {
    void install()
    return
  }
  if (action === 'delete_instance') {
    const gameUid = props.game.uid
    const deviceUid = props.device.uid
    const description = props.device.document.info?.name ?? undefined
    void confirm({
      tone: 'danger',
      title: t('core.games.deleteInstanceConfirm'),
      description,
      onOk: async () => {
        const target = resolveEditableDeviceTarget(
          api.rows.value,
          gameUid,
          deviceUid,
          'delete_instance'
        )
        if (!target) return
        try {
          await operations.run(target, deviceUid, 'delete_instance')
        } catch (error) {
          message.error(String(error))
        }
      },
    })
    return
  }
  void operate(action)
}
</script>

<style scoped>
.device-actions {
  --slot-width: 76px;
  --more-width: 88px;
  display: grid;
  grid-template-columns: var(--slot-width) var(--slot-width) var(--more-width);
  align-items: center;
  gap: 6px;
}

.device-actions--narrow {
  --slot-width: 72px;
  --more-width: 32px;
}

.slot-btn,
.more-btn {
  width: 100%;
  min-width: 0;
  padding-inline: 8px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}

.device-actions--narrow .slot-btn {
  padding-inline: 6px;
}

.device-actions--narrow .more-btn {
  padding-inline: 0;
}

.slot-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.more-btn :deep(.anticon-down) {
  font-size: 11px;
}

.slot-empty {
  display: block;
  min-height: 1px;
}

.no-action-placeholder {
  color: var(--ant-color-text-tertiary);
}
</style>
