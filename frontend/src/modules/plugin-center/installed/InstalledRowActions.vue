<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { MoreOutlined, SettingOutlined } from '@ant-design/icons-vue'
import PluginStatusTag from '../components/PluginStatusTag.vue'
import {
  LIFECYCLE_LABEL_KEYS,
  actionEditable,
  actionVisible,
  showPluginSettingsEntry,
  toggleState,
  updateActionLabel,
  type InstalledPluginView,
  type LifecycleAction,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'

/**
 * 已安装卡片右侧的状态与操作：
 * 所有已安装插件一律展示开关位保留对齐，核心插件或不可操作时置灰禁用。
 * 同一时刻只允许一个插件操作，忙时全部置灰。
 */
interface PrimaryAction {
  kind: LifecycleAction | 'upgrade'
  label: string
  editable: boolean
}
interface MenuAction {
  key: LifecycleAction | 'details'
  label: string
  editable: boolean
  danger: boolean
}

const props = defineProps<{
  view: InstalledPluginView
  /** 本行正在进行的操作文案；为空时显示插件状态。 */
  processingLabel: string | null
  /** 本行的更新正在进行。 */
  upgrading: boolean
}>()
const emit = defineEmits<{
  details: []
  lifecycle: [action: LifecycleAction]
  upgrade: []
}>()

const { t } = useI18n()
const router = useRouter()
const { data, lock, installation } = usePluginCenter()

const busy = computed(() => lock.busy.value)
const upgradeTask = computed(() =>
  props.view.upgrade ? installation.taskOf(props.view.upgrade.uid) : null
)
const cancelable = computed(
  () =>
    upgradeTask.value?.phase === 'running' ||
    (upgradeTask.value?.phase === 'queued' && upgradeTask.value.batch !== true)
)
const cancellingUpgrade = computed(() => upgradeTask.value?.cancelling === true)
const cancelUpgrade = () => {
  if (!props.view.upgrade) return
  void installation.cancel(props.view.upgrade.uid)
}
const runningAction = computed(() =>
  lock.current.value?.uid === props.view.uid ? lock.current.value.action : null
)
const toggle = computed(() => toggleState(props.view))
const switchDisabled = computed(() => busy.value || !toggle.value.visible || !toggle.value.editable)
const switchTooltip = computed(() => {
  if (props.view.core) return t('core.plugins.coreLockedHint')
  if (!toggle.value.visible || !toggle.value.editable)
    return t('core.plugins.toggleUnavailableHint')
  return undefined
})
const showSettings = computed(() =>
  showPluginSettingsEntry(props.view, data.settingsVisibility(props.view))
)

const primary = computed<PrimaryAction | null>(() => {
  const view = props.view
  // 一张卡片只放一个高优主按钮：更新 > 重载新代码 > 异常重试。
  if (view.upgrade && actionVisible(view.upgrade, 'install')) {
    const label = updateActionLabel(view.upgrade.version)
    return {
      kind: 'upgrade',
      label: t(label.key, label.params),
      editable: actionEditable(view.upgrade, 'install'),
    }
  }
  if (view.drift === 'needs_reload' && actionVisible(view, 'reload'))
    return {
      kind: 'reload',
      label: t('core.plugins.reload'),
      editable: actionEditable(view, 'reload'),
    }
  if (view.fault) {
    const retry = actionVisible(view, 'reload')
      ? 'reload'
      : actionVisible(view, 'enable')
        ? 'enable'
        : null
    if (retry)
      return { kind: retry, label: t('core.common.retry'), editable: actionEditable(view, retry) }
  }
  return null
})

const menuActions = computed<MenuAction[]>(() => {
  const view = props.view
  const item = (action: LifecycleAction, danger = false): MenuAction => ({
    key: action,
    label: t(LIFECYCLE_LABEL_KEYS[action]),
    editable: actionEditable(view, action),
    danger,
  })
  const items: MenuAction[] = [
    {
      key: 'details',
      label: t('core.plugins.details'),
      editable: true,
      danger: false,
    },
  ]
  if (actionVisible(view, 'reload') && primary.value?.kind !== 'reload') items.push(item('reload'))
  if (actionVisible(view, 'uninstall')) items.push(item('uninstall', true))
  return items
})

const runPrimary = () => {
  const action = primary.value
  if (!action) return
  if (action.kind === 'upgrade') emit('upgrade')
  else emit('lifecycle', action.kind)
}
const pickMenu = ({ key }: { key: string | number }) => {
  if (key === 'details') {
    emit('details')
    return
  }
  const found = menuActions.value.find(item => item.key === key)
  if (found?.editable && found.key !== 'details') emit('lifecycle', found.key)
}
const openSettings = () =>
  router.push({ name: 'PluginSettings', params: { pluginId: props.view.uid } })
</script>

<template>
  <div class="installed-row-actions">
    <a-tag
      v-if="processingLabel"
      class="installed-row-processing"
      color="processing"
      :bordered="false"
      role="status"
      :title="processingLabel"
      >{{ processingLabel }}</a-tag
    >
    <a-button
      v-if="cancelable"
      size="small"
      danger
      :loading="cancellingUpgrade"
      :disabled="cancellingUpgrade"
      @click.stop="cancelUpgrade"
      >{{ t('core.common.cancel') }}</a-button
    >
    <a-button
      v-else-if="primary"
      size="small"
      type="primary"
      ghost
      :loading="primary.kind === 'upgrade' ? upgrading : runningAction === primary.kind"
      :disabled="
        (primary.kind === 'upgrade' ? installation.installBlocked.value : busy) || !primary.editable
      "
      @click.stop="runPrimary"
      >{{ primary.label }}</a-button
    >
    <PluginStatusTag v-if="!processingLabel && !cancelable && !primary" :status="view.status" />

    <a-tooltip v-if="showSettings" :title="t('core.plugins.settings')">
      <a-button
        size="small"
        type="text"
        :aria-label="t('core.plugins.settings')"
        @click.stop="openSettings"
      >
        <template #icon><SettingOutlined /></template>
      </a-button>
    </a-tooltip>

    <a-tooltip :title="switchTooltip">
      <a-switch
        size="small"
        :aria-label="`${view.name} ${t('core.plugins.attribute.enabled')}`"
        :checked="toggle.checked"
        :loading="runningAction === 'enable' || runningAction === 'disable'"
        :disabled="switchDisabled"
        @change="emit('lifecycle', toggle.action)"
      />
    </a-tooltip>

    <a-dropdown placement="bottomRight" :disabled="busy">
      <a-button
        size="small"
        type="text"
        :disabled="busy"
        :aria-label="t('core.plugins.moreActions')"
        @click.stop
        ><template #icon><MoreOutlined /></template
      ></a-button>
      <template #overlay>
        <a-menu @click="pickMenu">
          <a-menu-item
            v-for="item in menuActions"
            :key="item.key"
            :disabled="!item.editable"
            :danger="item.danger"
            >{{ item.label }}</a-menu-item
          >
        </a-menu>
      </template>
    </a-dropdown>
  </div>
</template>

<style scoped>
.installed-row-actions {
  display: flex;
  margin-left: auto;
  min-height: 44px;
  flex-shrink: 0;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.installed-row-processing {
  margin-inline-end: 0;
}

/* 触控友好：视觉保持小巧，图标按钮通过间距 + 伪元素获得 44×44 热区，
   相邻热区之间仍保留 8px 间隔，不撑高行卡片。 */
.installed-row-actions :deep(.ant-btn) {
  position: relative;
  min-width: 44px;
  margin-block: 10px;
}

.installed-row-actions :deep(.ant-btn::after) {
  position: absolute;
  inset: -11px 0;
  border-radius: inherit;
  content: '';
}

.installed-row-actions :deep(.ant-switch) {
  position: relative;
  margin: 14px 8px;
}

.installed-row-actions :deep(.ant-switch::after) {
  position: absolute;
  inset: -14px -8px;
  border-radius: 999px;
  content: '';
}
</style>
