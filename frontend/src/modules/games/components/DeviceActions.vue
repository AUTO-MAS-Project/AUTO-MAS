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
import {
  declarativeGroups,
  declarativeValues,
  visibleGroups,
} from '@/plugin-panel/declarative/declarativeLayout'
import { useGameActionText } from '../useGameActionText'
import { resolveEditableDeviceTarget } from '../gamePresentation'

const props = defineProps<{ game: GameRow; device: GameDeviceRow }>()
const emit = defineEmits<{ edit: [kind: 'settings' | 'connection'] }>()
const { t, te } = useI18n()
const actionText = useGameActionText('device', () => props.game)
const { confirm } = useConfirm()
const operations = useGameTriggers()
const api = useGamesApi()
const primaryActions = ['open', 'close'] as const
const editActions = ['settings', 'connection'] as const
const actions = computed(() => {
  const groups = declarativeGroups(props.device.document.ui)
  const visible = visibleGroups(groups, declarativeValues(groups, props.device.document))
  return visible.find(group => group.name === 'action')?.hints ?? []
})
const visiblePrimaryActions = computed(() => primaryActions.filter(shown))
const compact = computed(() => visiblePrimaryActions.value.length > 1)
const moreActions = computed(() => {
  // 启停留在行内，编辑入口单独打开对话框。其余动作直接读取设备的触发器声明。
  const fields = actions.value.flatMap(hint => {
    const field = hint.field
    if (!field || !hint.state || hint.component !== 'button') return []
    if (primaryActions.some(key => key === field) || editActions.some(key => key === field))
      return []
    return shown(field) ? [field] : []
  })
  // 保持删除操作在普通命令之后。
  fields.sort((a, b) => Number(a === 'delete_instance') - Number(b === 'delete_instance'))
  return [...fields, ...editActions.filter(shown)]
})
const runningMenuAction = computed(() => moreActions.value.find(running))

function hint(action: string) {
  if (actions.value.some(item => item.field === action))
    return gameActionHint(props.game, props.device.uid, action)
}
function running(action: string) {
  return triggerBusy(hint(action))
}
function label(action: string) {
  const key =
    action === 'install_app'
      ? 'installApp'
      : action === 'delete_instance'
        ? 'deleteInstance'
        : action
  const fallback = `core.games.${key}`
  return (
    actionText(action, te(fallback) ? fallback : undefined) || hint(action)?.description || action
  )
}
function shown(action: string) {
  if (
    action === 'connection' &&
    !props.device.document.ui?.hints?.info?.some(hint => hint.editable)
  )
    return false
  return hint(action) !== undefined
}
function canRun(action: string) {
  return hint(action)?.editable === true
}

async function operate(action: string) {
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
