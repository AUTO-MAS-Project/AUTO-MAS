<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { hasTranslationInFallbackChain } from '@/i18n'
import {
  CopyOutlined,
  DeleteOutlined,
  DownOutlined,
  EditOutlined,
  EllipsisOutlined,
  FileZipOutlined,
  SettingOutlined,
  UpOutlined,
  UserAddOutlined,
} from '@ant-design/icons-vue'
import type { ScriptListItem } from '../scriptListModel'
import { isMaaFWFamily, maafwLabel, maafwLogo } from '@/plugins/maafwFamily'
import { useSpecialtyIssueReport } from '@/composables/useSpecialtyIssueReport'
import { fallbackToMaaFWLogo } from '@/utils/maafwProjectIcon'
import {
  getMaaFWScriptLogo,
  getScriptLogo,
  getScriptLogoAlt,
  isMaaEndPresetSupported,
  getScriptTypeLabel,
  getScriptTypeTagColor,
} from '../scriptListPresentation'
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
const { t, te, locale } = useI18n()
const configureLabel = (key: string) =>
  t(hasTranslationInFallbackChain(key, te, locale.value) ? key : 'core.plan.universal.gotoConfig')
const script = computed(() => props.script)
const { exportingScriptId, exportSpecialtyIssueReport, reportLabel } = useSpecialtyIssueReport(
  window.electronAPI.getLogger('专项问题包')
)
const issueReportLabel = computed(() => reportLabel(script.value))
const handleStartMAAConfig = (script: ScriptListItem) => emit('action', 'startMaaConfig', script)
const handleStartSRCConfig = (script: ScriptListItem) => emit('action', 'startSrcConfig', script)
const handleStartMaaEndConfig = (script: ScriptListItem) =>
  emit('action', 'startMaaEndConfig', script)
const handleStartOkwwConfig = (script: ScriptListItem) => emit('action', 'startOkwwConfig', script)
const handleStartWhimboxConfig = (script: ScriptListItem) =>
  emit('action', 'startWhimboxConfig', script)
const handleEdit = (script: ScriptListItem) => emit('action', 'edit', script)
const handleAddUser = (script: ScriptListItem) => emit('action', 'addUser', script)
const handleCopy = (script: ScriptListItem) => emit('action', 'copy', script)
const handleDeleteConfirm = (script: ScriptListItem) => emit('action', 'delete', script)
</script>
<script lang="ts">
export type ScriptCardAction =
  | 'startMaaConfig'
  | 'startSrcConfig'
  | 'startMaaEndConfig'
  | 'startOkwwConfig'
  | 'startWhimboxConfig'
  | 'edit'
  | 'addUser'
  | 'copy'
  | 'delete'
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
          v-if="isMaaFWFamily(script.type)"
          :src="getMaaFWScriptLogo(script)"
          :alt="maafwLabel(script.type)"
          class="script-logo"
          @error="fallbackToMaaFWLogo($event, script.iconSrc ?? maafwLogo(script.type))"
        />
        <img
          v-else
          :src="script.iconSrc ?? getScriptLogo(script.type)"
          :alt="getScriptLogoAlt(script.type)"
          @error="fallbackToMaaFWLogo($event, getScriptLogo(script.type))"
          class="script-logo"
        />
      </div>
      <div class="script-details">
        <h3 class="script-name">{{ script.name }}</h3>
        <div class="script-summary">
          <a-tag :color="getScriptTypeTagColor(script.type)" class="script-type">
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
      <a-button
        v-if="script.type === 'MAA' && !props.configuring"
        type="primary"
        ghost
        size="middle"
        @click="handleStartMAAConfig(script)"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ configureLabel('plugins.maa_adapter.comp.configureMaa') }}
      </a-button>
      <a-button
        v-if="script.type === 'MAA' && props.configuring"
        type="default"
        size="middle"
        disabled
        style="color: #52c41a; border-color: #52c41a"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ t('core.comp.configuring') }}
      </a-button>
      <a-button
        v-if="script.type === 'SRC' && !props.configuring"
        type="primary"
        ghost
        size="middle"
        @click="handleStartSRCConfig(script)"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ configureLabel('plugins.src_adapter.comp.configureSrc') }}
      </a-button>
      <a-button
        v-if="script.type === 'SRC' && props.configuring"
        type="default"
        size="middle"
        disabled
        style="color: #52c41a; border-color: #52c41a"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ t('core.comp.configuring') }}
      </a-button>
      <a-button
        v-if="isMaaEndPresetSupported(script) && !props.configuring"
        type="primary"
        ghost
        size="middle"
        @click="handleStartMaaEndConfig(script)"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ configureLabel('plugins.maaend_adapter.comp.configureMaaend') }}
      </a-button>
      <a-button
        v-if="isMaaEndPresetSupported(script) && props.configuring"
        type="default"
        size="middle"
        disabled
        style="color: #52c41a; border-color: #52c41a"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ t('core.comp.configuring') }}
      </a-button>
      <a-button
        v-if="script.type === 'Okww' && !props.configuring"
        type="primary"
        ghost
        size="middle"
        @click="handleStartOkwwConfig(script)"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ configureLabel('plugins.okww_adapter.comp.configureOkWw') }}
      </a-button>
      <a-button
        v-if="script.type === 'Okww' && props.configuring"
        type="default"
        size="middle"
        disabled
        style="color: #52c41a; border-color: #52c41a"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ t('core.comp.configuring') }}
      </a-button>
      <a-button
        v-if="script.type === 'Whimbox' && !props.configuring"
        type="primary"
        ghost
        size="middle"
        @click="handleStartWhimboxConfig(script)"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ configureLabel('plugins.whimbox_adapter.comp.configureWhimbox') }}
      </a-button>
      <a-button
        v-if="script.type === 'Whimbox' && props.configuring"
        type="default"
        size="middle"
        disabled
        style="color: #52c41a; border-color: #52c41a"
      >
        <template #icon>
          <SettingOutlined />
        </template>
        {{ t('core.comp.configuring') }}
      </a-button>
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
