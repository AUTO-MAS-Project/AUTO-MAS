<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import MarkdownIt from 'markdown-it'
import { DownOutlined, UpOutlined } from '@ant-design/icons-vue'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginOriginTag from '../components/PluginOriginTag.vue'
import PluginStatusTag from '../components/PluginStatusTag.vue'
import {
  actionEditable,
  installPhaseLabelKey,
  isInstallPhaseActive,
  updateActionLabel,
  type MarketEntryView,
  type PluginUpdateView,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'
import { showsUpdateButton, updatePhaseStatus } from '../updates/updatesModel'
import { installProgressPercent } from './installedModel'
import { formatDownloadedBytes } from '../pluginMetrics'

/** 已安装页签里的可展开更新详情：版本变化、更新进度与逐插件更新说明。 */
const props = defineProps<{ updates: readonly PluginUpdateView[] }>()
const emit = defineEmits<{ update: [entry: MarketEntryView] }>()

const { t } = useI18n()
const { installation } = usePluginCenter()
const openNotes = ref<Record<string, boolean>>({})
const markdown = new MarkdownIt({ html: false }).disable(['image', 'link', 'autolink', 'reference'])

const toggleNotes = (uid: string) => {
  openNotes.value = { ...openNotes.value, [uid]: !openNotes.value[uid] }
}
const updateLabel = (entry: MarketEntryView) => {
  const label = updateActionLabel(entry.version)
  return t(label.key, label.params)
}
const taskOf = (uid: string) => installation.taskOf(uid)
const active = (item: PluginUpdateView) => isInstallPhaseActive(taskOf(item.entry.uid)?.phase)
const cancelable = (item: PluginUpdateView) => {
  const task = taskOf(item.entry.uid)
  return task?.phase === 'running' || (task?.phase === 'queued' && task.batch !== true)
}
const progressOf = (item: PluginUpdateView) => {
  const task = taskOf(item.entry.uid)
  return installProgressPercent(task?.phase, task?.progressPercent)
}
const progressText = (item: PluginUpdateView) => {
  const task = taskOf(item.entry.uid)
  if (!task) return ''
  if (task.cancelling) return t('core.plugins.installCancelling')
  const detail = task.phase === 'running' ? task.detail : null
  return detail || t(installPhaseLabelKey(task.phase, true), {})
}
const bytesText = (item: PluginUpdateView) => {
  const task = taskOf(item.entry.uid)
  if (!task || task.phase !== 'running' || task.cancelling) return null
  return formatDownloadedBytes(task.downloadedBytes)
}
const cancelUpdate = (item: PluginUpdateView) => {
  void installation.cancel(item.entry.uid)
}
</script>

<template>
  <section class="installed-updates-panel">
    <ul class="installed-updates-list">
      <li
        v-for="item in props.updates"
        :key="item.entry.uid"
        class="installed-update-item"
        :class="{ 'is-active': active(item) }"
      >
        <div class="installed-update-row">
          <PluginAvatar :icon="item.entry.icon" :size="32" />
          <div class="installed-update-info">
            <div class="installed-update-heading">
              <strong class="installed-update-name" :title="item.entry.name">{{
                item.entry.name
              }}</strong>
              <PluginOriginTag :official="item.entry.official" :local="item.installed?.local" />
              <span v-if="item.fromVersion || item.toVersion" class="installed-update-versions">
                <span v-if="item.fromVersion">v{{ item.fromVersion }}</span>
                <span v-if="item.fromVersion && item.toVersion" aria-hidden="true">→</span>
                <strong v-if="item.toVersion">v{{ item.toVersion }}</strong>
              </span>
              <PluginStatusTag
                v-if="updatePhaseStatus(taskOf(item.entry.uid))"
                :status="updatePhaseStatus(taskOf(item.entry.uid))!"
              />
            </div>
            <div v-if="active(item)" class="installed-update-progress">
              <div
                v-if="taskOf(item.entry.uid)?.phase === 'running' && progressOf(item) === undefined"
                class="installed-update-indeterminate"
                aria-hidden="true"
              >
                <span />
              </div>
              <a-progress
                v-else-if="progressOf(item) !== undefined"
                :percent="progressOf(item)"
                :show-info="false"
                size="small"
                status="active"
              />
              <span class="installed-update-progress-text" :title="progressText(item)">
                {{ progressText(item) }}
              </span>
              <span v-if="bytesText(item)" class="installed-update-bytes">
                {{ bytesText(item) }}
                <span v-if="progressOf(item) !== undefined" class="installed-update-bytes-percent">
                  · {{ progressOf(item) }}%
                </span>
              </span>
            </div>
            <p v-else-if="item.entry.description" class="installed-update-desc">
              {{ item.entry.description }}
            </p>
          </div>

          <div class="installed-update-actions">
            <a-button
              type="text"
              size="small"
              :aria-expanded="Boolean(openNotes[item.entry.uid])"
              @click="toggleNotes(item.entry.uid)"
            >
              {{
                t(
                  openNotes[item.entry.uid]
                    ? 'core.plugins.updates.hideNotes'
                    : 'core.plugins.updates.showNotes'
                )
              }}
              <UpOutlined v-if="openNotes[item.entry.uid]" />
              <DownOutlined v-else />
            </a-button>
            <a-button
              v-if="cancelable(item)"
              danger
              size="small"
              :loading="taskOf(item.entry.uid)?.cancelling === true"
              :disabled="taskOf(item.entry.uid)?.cancelling === true"
              @click="cancelUpdate(item)"
              >{{ t('core.common.cancel') }}</a-button
            >
            <a-button
              v-else-if="showsUpdateButton(item.entry, taskOf(item.entry.uid))"
              size="small"
              type="primary"
              ghost
              :loading="active(item)"
              :disabled="
                installation.installBlocked.value || !actionEditable(item.entry, 'install')
              "
              @click="emit('update', item.entry)"
              >{{ updateLabel(item.entry) }}</a-button
            >
          </div>
        </div>

        <div v-show="openNotes[item.entry.uid]" class="installed-update-detail">
          <p v-if="item.entry.description" class="installed-update-detail-desc">
            {{ item.entry.description }}
          </p>
          <template v-if="item.entry.updateNotes.length">
            <section
              v-for="note in item.entry.updateNotes"
              :key="note.version"
              class="installed-update-note"
            >
              <h4 class="installed-update-note-version">v{{ note.version }}</h4>
              <!-- eslint-disable-next-line vue/no-v-html -- Markdown 关闭 HTML、图片和链接，文本由渲染器转义。 -->
              <div class="installed-update-note-body" v-html="markdown.render(note.body)" />
            </section>
            <p class="installed-update-note-limit">{{ t('core.plugins.releaseNotesLimit') }}</p>
          </template>
          <p v-else class="installed-update-note-empty">
            {{ t('core.plugins.updates.notesEmpty') }}
          </p>
        </div>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.installed-updates-panel {
  min-width: 0;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
  background: var(--ant-color-bg-container);
  box-shadow: var(--elevation-1);
  overflow: hidden;
}

.installed-updates-list {
  display: flex;
  margin: 0;
  padding: 0;
  flex-direction: column;
  list-style: none;
}

.installed-update-item + .installed-update-item {
  border-top: 1px solid var(--ant-color-border-secondary);
}

.installed-update-row {
  display: flex;
  padding: 12px 16px;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.installed-update-info {
  display: flex;
  min-width: 0;
  flex: 1 1 240px;
  flex-direction: column;
  gap: 4px;
}

.installed-update-heading {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.installed-update-name {
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.installed-update-versions {
  display: inline-flex;
  padding: 1px 8px;
  align-items: center;
  gap: 4px;
  border: 1px solid var(--ant-color-primary-border);
  border-radius: 6px;
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-text-secondary);
  font-family: var(--font-monospace);
  font-size: 11px;
  line-height: 18px;
}

.installed-update-versions strong {
  color: var(--ant-color-primary);
  font-weight: 600;
}

.installed-update-desc {
  margin: 0;
  overflow: hidden;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.installed-update-progress {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 2px;
}

.installed-update-progress :deep(.ant-progress) {
  margin: 0;
  line-height: 1;
}

.installed-update-indeterminate {
  position: relative;
  height: 6px;
  overflow: hidden;
  border-radius: 100px;
  background: var(--ant-color-fill-secondary);
}

.installed-update-indeterminate span {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -40%;
  width: 40%;
  border-radius: 100px;
  background: var(--ant-color-primary);
  animation: installed-update-indeterminate 1.2s ease-in-out infinite;
}

@keyframes installed-update-indeterminate {
  0% {
    left: -40%;
  }

  100% {
    left: 100%;
  }
}

.installed-update-progress-text {
  overflow: hidden;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.installed-update-bytes {
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 18px;
}

.installed-update-bytes-percent {
  color: var(--ant-color-primary);
  font-weight: 600;
}

.installed-update-actions {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 8px;
}

.installed-update-actions :deep(.ant-btn) {
  position: relative;
  display: inline-flex;
  min-width: 44px;
  align-items: center;
  gap: 4px;
}

.installed-update-actions :deep(.ant-btn::after) {
  position: absolute;
  inset: -11px 0;
  border-radius: inherit;
  content: '';
}

.installed-update-detail {
  padding: 0 16px 14px 60px;
  overflow-wrap: anywhere;
}

.installed-update-detail-desc {
  margin: 0 0 10px;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 20px;
}

.installed-update-note + .installed-update-note {
  margin-top: 12px;
}

.installed-update-note-version {
  margin: 0 0 4px;
  font-family: var(--font-monospace);
  font-size: 12px;
  font-weight: 600;
  line-height: 18px;
}

.installed-update-note-body {
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 21px;
}

.installed-update-note-body :deep(ul),
.installed-update-note-body :deep(ol) {
  padding-inline-start: 20px;
  margin-block: 4px;
}

.installed-update-note-body :deep(p) {
  margin-block: 4px;
}

.installed-update-note-body :deep(pre) {
  white-space: pre-wrap;
}

.installed-update-note-limit,
.installed-update-note-empty {
  margin: 10px 0 0;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 18px;
}

@media (max-width: 640px) {
  .installed-update-detail {
    padding-left: 16px;
  }
}
</style>
