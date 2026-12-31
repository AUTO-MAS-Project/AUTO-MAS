<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  CopyOutlined,
  DeleteOutlined,
  DownOutlined,
  EditOutlined,
  EllipsisOutlined,
  FileZipOutlined,
  UpOutlined,
  UserAddOutlined,
} from '@ant-design/icons-vue'
import ConfigSourceActions from '@/plugin-panel/widgets/ConfigSourceActions.vue'
import type { ScriptListItem } from '@/modules/scripts/scriptListModel'
import { isMaaFWFamily, maafwLabel, maafwLogo } from '@/core/scripts/maafwFamily'
import { useSpecialtyIssueReport } from '@/core/services/useSpecialtyIssueReport'
import { fallbackToMaaFWLogo } from '@/core/plugins/maafwProjectIcon'
import { getMaaFWScriptLogo, getScriptLogo, getScriptTypeLabel } from '../scriptListPresentation'
const props = defineProps<{
  script: ScriptListItem
  configuring: boolean
  collapsed: boolean
  searching?: boolean
  copyingScriptId?: string | null
}>()
const emit = defineEmits<{
  action: [action: ScriptCardAction, script: ScriptListItem]
  toggleUsers: [scriptId: string]
}>()
const { t } = useI18n()
const script = computed(() => props.script)
const { exportingScriptId, exportSpecialtyIssueReport, reportLabel } = useSpecialtyIssueReport(
  window.electronAPI.getLogger('专项问题包')
)
const issueReportLabel = computed(() => reportLabel(script.value))
const handleEdit = (script: ScriptListItem) => emit('action', 'edit', script)
const handleAddUser = (script: ScriptListItem) => emit('action', 'addUser', script)
const handleCopy = (script: ScriptListItem) => emit('action', 'copy', script)
const handleDeleteConfirm = (script: ScriptListItem) => emit('action', 'delete', script)
</script>
<script lang="ts">
export type ScriptCardAction = 'startConfig' | 'viewConfig' | 'edit' | 'addUser' | 'copy' | 'delete'
</script>
<template>
  <div class="script-header" :class="{ 'is-collapsed': props.collapsed }">
    <div class="script-info">
      <span
        class="script-drag-handle"
        :title="t('core.comp.dragReorder')"
        :aria-label="t('core.comp.dragReorder')"
      >
        <span class="script-drag-dots" aria-hidden="true"></span>
      </span>
      <div class="script-logo-container">
        <!-- 特调用注册表里声明的图标；通用 MaaFW 用项目自己的图标，取不到回退 MaaFW 图标 -->
        <img
          v-if="!script.typeLabel && isMaaFWFamily(script.type)"
          :src="getMaaFWScriptLogo({ id: script.id, type: script.type, iconSrc: script.iconSrc })"
          :alt="maafwLabel(script.type)"
          class="script-logo"
          @error="fallbackToMaaFWLogo($event, script.iconSrc ?? maafwLogo(script.type))"
        />
        <img
          v-else
          :src="script.iconSrc ?? getScriptLogo()"
          :alt="getScriptTypeLabel(script)"
          @error="fallbackToMaaFWLogo($event, getScriptLogo())"
          class="script-logo"
        />
      </div>
      <div class="script-details">
        <h3 class="script-name">{{ script.name }}</h3>
        <div class="script-summary">
          <a-tag class="script-type">
            {{ getScriptTypeLabel(script) }}
          </a-tag>
          <!-- 收起后也能看出这个托管下有几个账号 -->
          <span v-if="!script.usersLoadError" class="script-user-count">
            {{ t('core.scripts.userCount', { count: script.users.length }, script.users.length) }}
          </span>
        </div>
      </div>
    </div>
    <div class="header-actions">
      <ConfigSourceActions
        compact
        :actions="script.configActions ?? []"
        :config-label="t('core.plan.universal.gotoConfig')"
        :view-label="t('core.scheduler.mode.scriptView')"
        :disabled="props.configuring"
        @start="emit('action', $event === 'view' ? 'viewConfig' : 'startConfig', script)"
      />
      <a-button size="middle" @click="handleEdit(script)">
        <template #icon>
          <EditOutlined />
        </template>
        {{ t('core.comp.editScript') }}
      </a-button>
      <a-button
        type="primary"
        ghost
        size="middle"
        class="action-button"
        @click="handleAddUser(script)"
      >
        <template #icon>
          <UserAddOutlined />
        </template>
        {{ t('core.comp.addUser') }}
      </a-button>
      <a-dropdown :trigger="['click']">
        <a-button
          type="text"
          size="middle"
          class="action-button"
          :title="t('core.comp.more')"
          :aria-label="t('core.comp.more')"
          :loading="props.copyingScriptId === script.id || exportingScriptId === script.id"
          :disabled="Boolean(props.copyingScriptId)"
        >
          <template #icon>
            <EllipsisOutlined />
          </template>
        </a-button>
        <template #overlay>
          <a-menu>
            <a-menu-item key="copy" @click="handleCopy(script)">
              <CopyOutlined />
              {{ t('core.comp.copyScript') }}
            </a-menu-item>
            <a-menu-item
              v-if="issueReportLabel"
              key="export-issue-report"
              :disabled="Boolean(exportingScriptId)"
              @click="exportSpecialtyIssueReport(script.id, script)"
            >
              <FileZipOutlined />
              {{ t('core.comp.exportSpecialtyIssueReport', { label: issueReportLabel }) }}
            </a-menu-item>
            <a-menu-divider />
            <a-menu-item key="delete" danger @click="handleDeleteConfirm(script)">
              <DeleteOutlined />
              {{ t('core.comp.deleteScript') }}
            </a-menu-item>
          </a-menu>
        </template>
      </a-dropdown>
      <a-tooltip
        :title="
          props.searching
            ? t('core.comp.expandUsersWhileSearching')
            : props.collapsed
              ? t('core.comp.expandUsers')
              : t('core.comp.collapseUsers')
        "
      >
        <a-button
          type="text"
          size="middle"
          class="action-button"
          :disabled="props.searching"
          :aria-label="props.collapsed ? t('core.comp.expandUsers') : t('core.comp.collapseUsers')"
          @click="emit('toggleUsers', script.id)"
        >
          <template #icon>
            <DownOutlined v-if="props.collapsed" />
            <UpOutlined v-else />
          </template>
        </a-button>
      </a-tooltip>
    </div>
  </div>
</template>
<style scoped src="./scriptCardHeader.css"></style>
<style scoped src="./scriptListDrag.css"></style>
