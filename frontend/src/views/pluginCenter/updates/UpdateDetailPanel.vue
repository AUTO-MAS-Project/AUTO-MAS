<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import MarkdownIt from 'markdown-it'
import { DownloadOutlined } from '@ant-design/icons-vue'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginOriginTag from '../components/PluginOriginTag.vue'
import PluginStatusTag from '../components/PluginStatusTag.vue'
import {
  actionEditable,
  isInstallPhaseActive,
  updateActionLabel,
  type PluginUpdateView,
} from '../pluginCenterModel'
import type { InstallTask } from '../usePluginInstallation'
import { showsUpdateButton, updatePhaseStatus } from './updatesModel'

/** 「更新」页签右侧详情面板：选中插件版本变更信息、更新按钮与完整 Markdown 更新日志。 */
const props = defineProps<{
  item: PluginUpdateView
  task: InstallTask | null
  busy: boolean
}>()
const emit = defineEmits<{ update: []; cancel: [] }>()

const { t } = useI18n()

// 插件正文来自外部仓库，只展示排版和文本，不加载外部图片或提供页内导航。
const markdown = new MarkdownIt({ html: false }).disable(['image', 'link', 'autolink', 'reference'])

const phase = computed(() => updatePhaseStatus(props.task))
const showButton = computed(() => showsUpdateButton(props.item.entry, props.task))
const updating = computed(() => isInstallPhaseActive(props.task?.phase))
const cancelable = computed(
  () =>
    props.task?.phase === 'running' || (props.task?.phase === 'queued' && props.task.batch !== true)
)
const buttonText = computed(() => {
  const label = updateActionLabel(props.item.toVersion)
  return t(label.key, label.params)
})
</script>

<template>
  <section class="updates-detail">
    <div class="updates-detail-head">
      <div class="updates-detail-hero">
        <PluginAvatar :icon="item.entry.icon" :size="48" />
        <div class="updates-detail-meta">
          <div class="updates-detail-title">
            <h3 class="updates-detail-name">{{ item.entry.name }}</h3>
            <PluginOriginTag :official="item.entry.official" :local="item.installed?.local" />
          </div>
          <div v-if="item.fromVersion || item.toVersion" class="updates-detail-versions">
            <span v-if="item.fromVersion">v{{ item.fromVersion }}</span>
            <span v-if="item.fromVersion && item.toVersion" aria-hidden="true">→</span>
            <strong v-if="item.toVersion">v{{ item.toVersion }}</strong>
          </div>
        </div>
      </div>

      <div class="updates-detail-actions">
        <span
          v-if="task?.detail || task?.cancelling"
          class="updates-detail-step"
          :title="task?.detail ?? undefined"
          >{{ task?.cancelling ? t('core.plugins.installCancelling') : task?.detail }}</span
        >
        <PluginStatusTag v-if="phase" :status="phase" />
        <a-button
          v-if="cancelable"
          danger
          :loading="task?.cancelling === true"
          :disabled="task?.cancelling === true"
          @click="emit('cancel')"
          >{{ t('core.common.cancel') }}</a-button
        >
        <a-button
          v-else-if="showButton"
          type="primary"
          :loading="updating"
          :disabled="busy || !actionEditable(item.entry, 'install')"
          @click="emit('update')"
        >
          <template #icon><DownloadOutlined /></template>
          {{ buttonText }}
        </a-button>
      </div>
    </div>

    <div class="updates-detail-body">
      <template v-if="item.entry.updateNotes.length">
        <div class="updates-notes-list">
          <section
            v-for="note in item.entry.updateNotes"
            :key="note.version"
            class="updates-note-section"
          >
            <h4 class="updates-note-version">v{{ note.version }}</h4>
            <!-- eslint-disable-next-line vue/no-v-html -- Markdown 关闭 HTML、图片和链接，文本由渲染器转义。 -->
            <div class="updates-note-markdown" v-html="markdown.render(note.body)" />
          </section>
        </div>
        <p class="updates-notes-limit">{{ t('core.plugins.releaseNotesLimit') }}</p>
      </template>
      <p v-else class="updates-notes-empty">{{ t('core.plugins.updates.noReleaseNotes') }}</p>
    </div>
  </section>
</template>

<style scoped>
.updates-detail {
  display: flex;
  min-width: 0;
  flex-direction: column;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
  background: var(--ant-color-bg-container);
  overflow: hidden;
}

.updates-detail-head {
  display: flex;
  padding: 18px 20px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.updates-detail-hero {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 12px;
}

.updates-detail-meta {
  min-width: 0;
}

.updates-detail-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.updates-detail-name {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  line-height: 24px;
}

.updates-detail-versions {
  display: inline-flex;
  margin-top: 4px;
  padding: 1px 8px;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--ant-color-primary-border);
  border-radius: 6px;
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
  font-family: var(--font-monospace);
  font-size: 12px;
  line-height: 20px;
}

.updates-detail-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.updates-detail-step {
  max-width: 220px;
  overflow: hidden;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.updates-detail-body {
  flex: 1;
  padding: 18px 20px;
  overflow-wrap: anywhere;
}

.updates-notes-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.updates-note-version {
  margin: 0 0 6px;
  font-family: var(--font-monospace);
  font-size: 13px;
  font-weight: 600;
}

.updates-note-markdown {
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 22px;
}

.updates-note-markdown :deep(ul),
.updates-note-markdown :deep(ol) {
  padding-inline-start: 20px;
  margin-block: 4px;
}

.updates-note-markdown :deep(p) {
  margin-block: 4px;
}

.updates-note-markdown :deep(pre) {
  white-space: pre-wrap;
}

.updates-notes-limit {
  margin: 16px 0 0;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
}

.updates-notes-empty {
  margin: 0;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
}
</style>
