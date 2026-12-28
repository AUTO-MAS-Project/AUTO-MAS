<template>
  <a-space v-if="visiblePrimaryActions.length || moreActions.length" :size="8">
    <a-button
      v-for="action in visiblePrimaryActions"
      :key="action"
      :type="action === 'open' ? 'primary' : 'default'"
      :ghost="action === 'open'"
      :danger="action === 'close'"
      size="middle"
      class="row-action-btn"
      :class="{ 'row-action-btn--compact': compact }"
      :title="compact ? label(action) : undefined"
      :aria-label="label(action)"
      :loading="running(action)"
      :disabled="!canRun(action)"
      @click="operate(action)"
    >
      <template #icon>
        <PlayCircleOutlined v-if="action === 'open'" />
        <PoweroffOutlined v-else />
      </template>
      <template v-if="!compact">{{ label(action) }}</template>
    </a-button>

    <a-dropdown v-if="moreActions.length" :trigger="['click']" placement="bottomRight">
      <a-button
        type="text"
        :aria-label="t('core.games.more')"
        :aria-busy="!!runningMenuAction"
        :title="runningMenuAction ? label(runningMenuAction) : t('core.games.more')"
      >
        <template #icon>
          <LoadingOutlined v-if="runningMenuAction" />
          <EllipsisOutlined v-else />
        </template>
      </a-button>
      <template #overlay>
        <a-menu @click="menuAction">
          <a-menu-item
            v-for="action in moreActions"
            :key="action"
            :danger="action === 'delete_instance'"
            :disabled="!canRun(action)"
          >
            <LoadingOutlined v-if="running(action)" aria-hidden="true" />
            {{ label(action) }}
          </a-menu-item>
        </a-menu>
      </template>
    </a-dropdown>
  </a-space>
  <span v-else class="no-action-placeholder">—</span>
</template>

<script setup lang="ts">
import { triggerBusy } from '@/core/services/backgroundTasks'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { useConfirm } from '@/shared/composables/useConfirm'
import {
  EllipsisOutlined,
  LoadingOutlined,
  PlayCircleOutlined,
  PoweroffOutlined,
} from '@ant-design/icons-vue'
import type { GameRow, GameDeviceRow } from '@/core/games/games'
import { gameActionHint } from '@/core/games/games'
import { useGameTriggers } from '@/core/games/useGameTriggers'
import { useGamesApi } from '@/core/games/useGamesApi'
import { useGameActionText } from '../useGameActionText'
import { resolveEditableDeviceTarget } from '../gamePresentation'

const props = defineProps<{ game: GameRow; device: GameDeviceRow }>()
const emit = defineEmits<{ edit: [kind: 'settings' | 'connection'] }>()
const { t } = useI18n()
const actionText = useGameActionText('device', () => props.game)
const { confirm } = useConfirm()
const operations = useGameTriggers()
const api = useGamesApi()
const primaryActions = ['open', 'close'] as const
const instanceActions = [
  'show',
  'hide',
  'minimize',
  'maximize',
  'open_store',
  'update_game',
  'install_app',
  'delete_instance',
] as const
const editActions = ['settings', 'connection'] as const
type InstanceAction = (typeof primaryActions)[number] | (typeof instanceActions)[number]
type EditAction = (typeof editActions)[number]
type Action = InstanceAction | EditAction

const visiblePrimaryActions = computed(() => primaryActions.filter(shown))
const compact = computed(() => visiblePrimaryActions.value.length > 1)
const moreActions = computed(() => [...instanceActions, ...editActions].filter(shown))
const runningMenuAction = computed(() => instanceActions.find(running))

function hint(action: Action) {
  return gameActionHint(props.game, props.device.uid, action)
}
function running(action: Action) {
  return triggerBusy(hint(action))
}
function label(action: Action) {
  const key = {
    update_game: 'update',
    install_app: 'installApp',
    delete_instance: 'deleteInstance',
  }
  return actionText(
    action,
    `core.games.${action in key ? key[action as keyof typeof key] : action}`
  )
}
function shown(action: Action) {
  if (
    action === 'connection' &&
    !props.device.document.ui?.hints?.info?.some(hint => hint.editable)
  )
    return false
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
  const gameUid = props.game.uid
  const deviceUid = props.device.uid
  const target = () =>
    resolveEditableDeviceTarget(api.rows.value, gameUid, deviceUid, 'install_app')
  try {
    const [path] = await window.electronAPI.selectFile([{ name: 'APK', extensions: ['apk'] }])
    if (!path) return
    const row = target()
    if (!row) return
    await api.updateDevice(row, deviceUid, { installation: { path } })
    const updated = target()
    if (updated) await operations.run(updated, deviceUid, 'install_app')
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
      title: actionText('delete_instance', 'core.games.deleteInstanceConfirm', 'confirm'),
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
.row-action-btn {
  width: 88px;
  padding-inline: 0;
}

.row-action-btn--compact {
  width: 40px;
}

.no-action-placeholder {
  color: var(--ant-color-text-tertiary);
}
</style>
