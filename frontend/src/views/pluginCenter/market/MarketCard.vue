<script setup lang="ts">
import { computed, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginOriginTag from '../components/PluginOriginTag.vue'
import MarketInstallStatus from './MarketInstallStatus.vue'
import type { InstallTask } from '../usePluginInstallation'
import {
  actionEditable,
  actionVisible,
  isInstallPhaseActive,
  joinSegments,
  marketAction,
  updateActionLabel,
  type MarketEntryView,
} from '../pluginCenterModel'

/**
 * 市场卡片：点击头部或简介打开右侧详情抽屉；描述、标签保留固定高度使卡片等大；
 * 底部栏左侧显示作者，右侧显示安装/更新/已安装按钮。
 */
const props = defineProps<{ entry: MarketEntryView; task: InstallTask | null; busy: boolean }>()
const emit = defineEmits<{ details: []; install: []; cancel: [] }>()
const { t } = useI18n()
const nameId = useId()

const action = computed(() => marketAction(props.entry))
const installing = computed(() => isInstallPhaseActive(props.task?.phase))
/** 运行中可取消下载；本页点选排队的条目也可取消（「全部更新」批处理项由其统一管理）。 */
const cancelable = computed(
  () =>
    props.task?.phase === 'running' || (props.task?.phase === 'queued' && props.task.batch !== true)
)
const showButton = computed(
  () => action.value !== 'installed' && !installing.value && actionVisible(props.entry, 'install')
)
const buttonText = computed(() => {
  if (action.value !== 'update') return t('core.plugins.install')
  const label = updateActionLabel(props.entry.version)
  return t(label.key, label.params)
})
const versionText = computed(() =>
  joinSegments([
    props.entry.version ? `v${props.entry.version}` : null,
    props.entry.updateAvailable && props.entry.installedVersion
      ? t('core.plugins.installedVersion', { version: props.entry.installedVersion })
      : null,
  ])
)
</script>

<template>
  <article class="market-card" :aria-labelledby="nameId">
    <div
      class="market-card-body"
      role="button"
      tabindex="0"
      @click="emit('details')"
      @keydown.enter.prevent="emit('details')"
    >
      <div class="market-card-head">
        <PluginAvatar :icon="entry.icon" :size="40" />
        <div class="market-card-title">
          <div class="market-card-name-row">
            <strong :id="nameId" class="market-card-name" :title="entry.name">{{
              entry.name
            }}</strong>
            <PluginOriginTag :official="entry.official" />
          </div>
          <div class="market-card-sub" :title="versionText || undefined">{{ versionText }}</div>
        </div>
      </div>

      <p class="market-card-description" :title="entry.description ?? undefined">
        {{ entry.description }}
      </p>

      <div class="market-card-tags">
        <a-tag v-for="tag in entry.tags.slice(0, 3)" :key="tag" :bordered="false">{{ tag }}</a-tag>
      </div>
    </div>

    <MarketInstallStatus v-if="task && task.phase !== 'succeeded'" :task="task" />

    <div class="market-card-footer">
      <span class="market-card-author" :title="entry.author ?? undefined">{{
        entry.author ?? ''
      }}</span>
      <div class="market-card-actions">
        <a-button
          v-if="action === 'installed' && !cancelable"
          size="small"
          class="market-installed-btn"
          @click="emit('details')"
          >{{ t('core.plugins.alreadyInstalled') }}</a-button
        >
        <a-button
          v-else-if="cancelable"
          size="small"
          danger
          :loading="task?.cancelling === true"
          :disabled="task?.cancelling === true"
          @click="emit('cancel')"
          >{{ t('core.common.cancel') }}</a-button
        >
        <a-button
          v-else-if="showButton"
          size="small"
          type="primary"
          :ghost="action === 'update'"
          :disabled="busy || !actionEditable(entry, 'install')"
          @click="emit('install')"
          >{{ buttonText }}</a-button
        >
      </div>
    </div>
  </article>
</template>

<style scoped>
.market-card {
  display: flex;
  min-width: 0;
  box-sizing: border-box;
  flex-direction: column;
  gap: 10px;
  padding: 16px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 16px;
  background: var(--ant-color-bg-container);
  transition: border-color 0.18s;
}

.market-card:hover {
  border-color: var(--ant-color-primary-border);
}

.market-card-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  cursor: pointer;
}

.market-card-body:focus-visible {
  border-radius: 8px;
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: 2px;
}

.market-card-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.market-card-title {
  min-width: 0;
  flex: 1;
}

.market-card-name-row {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 6px;
}

.market-card-name {
  overflow: hidden;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-card-body:hover .market-card-name {
  color: var(--ant-color-primary);
}

.market-card-sub {
  min-height: 18px;
  overflow: hidden;
  color: var(--ant-color-text-tertiary);
  font-family: var(--font-monospace);
  font-size: 11px;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-card-description {
  display: -webkit-box;
  min-height: 60px;
  margin: 0;
  overflow: hidden;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
}

/* 标签只占一行：放不下的整枚折到被裁掉的第二行，不出现半截标签。 */
.market-card-tags {
  display: flex;
  height: 22px;
  flex-wrap: wrap;
  gap: 6px;
  overflow: hidden;
}

.market-card-tags :deep(.ant-tag) {
  max-width: 100%;
  margin-inline-end: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.market-card-footer {
  display: flex;
  min-height: 28px;
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.market-card-author {
  min-width: 0;
  overflow: hidden;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-card-actions {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 8px;
}

.market-installed-btn {
  color: var(--ant-color-text-secondary);
}
</style>
