<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginOriginTag from '../components/PluginOriginTag.vue'
import {
  installPhaseLabelKey,
  isInstallPhaseActive,
  isInstallRestartPhase,
  joinSegments,
  usageSegments,
  type InstalledPluginView,
  type LifecycleAction,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'
import InstalledRowActions from './InstalledRowActions.vue'

/** 已安装紧凑横向卡片：点击左侧打开详情抽屉，右侧为统一状态、开关占位与操作。 */
const props = defineProps<{ view: InstalledPluginView }>()
const emit = defineEmits<{
  details: []
  lifecycle: [action: LifecycleAction]
  upgrade: []
}>()

const { t } = useI18n()
const { data, lock, installation } = usePluginCenter()

/** 正在执行的启停卸载沿用过渡状态词条；卸载没有对应的运行状态，单列一条。 */
const RUNNING_LABELS: Record<LifecycleAction, string> = {
  enable: 'core.plugins.state.enabling',
  disable: 'core.plugins.state.disabling',
  reload: 'core.plugins.state.reloading',
  uninstall: 'core.plugins.operation.uninstalling',
}

const summaryText = computed(() => {
  const view = props.view
  const usage = usageSegments(data.usageOf(view)).map(segment =>
    t(segment.key, { count: segment.count })
  )
  return joinSegments([
    view.description,
    ...usage,
    view.drift ? t(`core.plugins.drift.${view.drift}`) : null,
    !view.description && !usage.length ? view.author : null,
  ])
})

const upgradeTask = computed(() =>
  props.view.upgrade ? installation.taskOf(props.view.upgrade.uid) : null
)
const upgrading = computed(() => isInstallPhaseActive(upgradeTask.value?.phase))
const processingLabel = computed(() => {
  const current = lock.current.value
  if (current?.uid === props.view.uid && current.action !== 'install')
    return t(RUNNING_LABELS[current.action])
  const task = upgradeTask.value
  if (!task || !upgrading.value) return null
  return t(
    task.phase === 'queued'
      ? 'core.plugins.installPhase.queued'
      : 'core.plugins.installPhase.upgrading'
  )
})
/** 等待重启、重启、恢复这几段的长说明放在信息区，不塞进状态位。 */
const progressDetail = computed(() => {
  const task = upgradeTask.value
  return task && isInstallRestartPhase(task.phase)
    ? t(installPhaseLabelKey(task.phase, task.upgrade))
    : null
})
</script>

<template>
  <article
    class="installed-card"
    :class="{ 'is-disabled': !view.enabled && !view.fault, 'is-fault': view.fault }"
  >
    <button type="button" class="installed-card-main" @click="emit('details')">
      <PluginAvatar :icon="view.icon" :size="40" />
      <span class="installed-card-text">
        <span class="installed-card-title">
          <strong class="installed-card-name" :title="view.name">{{ view.name }}</strong>
          <span v-if="view.version" class="installed-card-version">v{{ view.version }}</span>
          <PluginOriginTag :official="view.official" :local="view.local && !view.core" />
        </span>
        <span v-if="progressDetail" class="installed-card-sub" :title="progressDetail">{{
          progressDetail
        }}</span>
        <span v-else-if="view.error" class="installed-card-error" :title="view.error">{{
          view.error
        }}</span>
        <span v-else-if="summaryText" class="installed-card-sub" :title="summaryText">{{
          summaryText
        }}</span>
      </span>
    </button>

    <InstalledRowActions
      :view="view"
      :processing-label="processingLabel"
      :upgrading="upgrading"
      @details="emit('details')"
      @lifecycle="action => emit('lifecycle', action)"
      @upgrade="emit('upgrade')"
    />
  </article>
</template>

<style scoped>
.installed-card {
  display: flex;
  min-width: 0;
  padding: 12px 14px;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
  background: var(--ant-color-bg-container);
  transition:
    border-color 0.15s,
    box-shadow 0.15s,
    opacity 0.15s;
}

.installed-card:hover {
  border-color: var(--ant-color-primary-border);
  box-shadow: var(--ant-box-shadow-tertiary);
}

.installed-card.is-disabled {
  opacity: 0.78;
}

.installed-card.is-fault {
  border-color: var(--ant-color-error-border);
}

.installed-card-main {
  display: flex;
  min-width: 0;
  flex: 1 1 200px;
  padding: 2px 0;
  align-items: center;
  gap: 12px;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.installed-card-main:focus-visible {
  border-radius: 8px;
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: 2px;
}

.installed-card-text {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 2px;
}

.installed-card-title {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 6px;
}

.installed-card-name {
  overflow: hidden;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.installed-card-main:hover .installed-card-name {
  color: var(--ant-color-primary);
}

.installed-card-version {
  flex-shrink: 0;
  color: var(--ant-color-text-tertiary);
  font-family: var(--font-monospace);
  font-size: 11px;
  line-height: 18px;
}

.installed-card-sub,
.installed-card-error {
  overflow: hidden;
  font-size: 12px;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.installed-card-sub {
  color: var(--ant-color-text-secondary);
}

.installed-card-error {
  color: var(--ant-color-error);
}
</style>
