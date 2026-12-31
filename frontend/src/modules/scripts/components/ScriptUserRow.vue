<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { DeleteOutlined, EditOutlined, HolderOutlined } from '@ant-design/icons-vue'
import SettingToggleButton from '@/core/ui/SettingToggleButton.vue'
import { useConfirm } from '@/shared/composables/useConfirm'
import type { ScriptListItem, ScriptListUser } from '@/modules/scripts/scriptListModel'
import { getUserConfigSummary } from '../scriptListPresentation'
const TAG_LIMIT = 3

const props = defineProps<{
  script: ScriptListItem
  user: ScriptListUser
  accountExpanded: boolean
  passwordExpanded: boolean
  canReorder?: boolean
  deleteUser: (user: ScriptListUser) => void | Promise<unknown>
}>()
const emit = defineEmits<{
  edit: [user: ScriptListUser]
  toggleStatus: [user: ScriptListUser]
  toggleDisclosure: [userId: string, kind: 'account' | 'password']
}>()
const { t } = useI18n()
const { confirm } = useConfirm()
const user = computed(() => props.user)
const tagsExpanded = ref(false)
const allTags = computed(() => user.value.info.tags ?? [])
const visibleTags = computed(() =>
  tagsExpanded.value ? allTags.value : allTags.value.slice(0, TAG_LIMIT)
)
const hiddenTagCount = computed(() => Math.max(0, allTags.value.length - TAG_LIMIT))
const configSummary = computed(() => getUserConfigSummary(user.value))

const copyAndExpand = async (
  target: ScriptListUser,
  kind: 'account' | 'password',
  value: string
) => {
  emit('toggleDisclosure', target.id, kind)
  if (!value) return
  try {
    await navigator.clipboard.writeText(value)
    message.success(
      t(
        kind === 'password'
          ? 'core.comp.passwordCopiedClipboard'
          : 'core.comp.accountCopiedClipboard'
      )
    )
  } catch {
    message.error(t('core.comp.copyFailed'))
  }
}
const handleUserIdClick = (target: ScriptListUser) =>
  copyAndExpand(target, 'account', target.info.id || '')
const handlePasswordClick = (target: ScriptListUser) =>
  copyAndExpand(target, 'password', target.info.password || '')
const handleEditUser = (target: ScriptListUser) => emit('edit', target)
const handleToggleUserStatus = (target: ScriptListUser) => emit('toggleStatus', target)
const handleDeleteUser = (target: ScriptListUser) => {
  void confirm({
    tone: 'danger',
    title: t('core.comp.deleteThisUser'),
    description: t('core.comp.thisCannotBeUndone'),
    okText: t('core.comp.ok'),
    cancelText: t('core.comp.cancel'),
    onOk: () => props.deleteUser(target),
  })
}
const getUserIdDisplayText = (target: ScriptListUser): string => {
  const userIdValue = target.info.id || ''
  if (props.accountExpanded) {
    return userIdValue ? `账号: ${userIdValue}` : '账号: 未设置'
  }
  return '账号'
}
const getPasswordDisplayText = (target: ScriptListUser): string => {
  const passwordValue = target.info.password || ''
  if (props.passwordExpanded) {
    return passwordValue ? `密码: ${passwordValue}` : '密码: 未设置'
  }
  return '密码'
}
</script>
<template>
  <div :key="user.id" class="user-item" :class="{ 'is-disabled': user.info.enabled === false }">
    <span
      v-if="props.canReorder"
      class="user-drag-handle"
      :title="t('core.comp.dragReorder')"
      :aria-label="t('core.comp.dragReorder')"
    >
      <HolderOutlined aria-hidden="true" />
    </span>
    <div class="user-info">
      <div class="user-name-section">
        <span class="user-name">{{ user.info.name }}</span>
        <button
          v-if="user.showAccount"
          type="button"
          class="clickable-tag"
          :class="{ opened: props.accountExpanded }"
          @click="handleUserIdClick(user)"
        >
          {{ getUserIdDisplayText(user) }}
        </button>

        <button
          v-if="user.info.password !== undefined"
          type="button"
          class="clickable-tag"
          :class="{ opened: props.passwordExpanded }"
          @click="handlePasswordClick(user)"
        >
          {{ getPasswordDisplayText(user) }}
        </button>

        <span v-if="configSummary" class="user-config-summary" :title="configSummary">
          {{ configSummary }}
        </span>
      </div>

      <!-- 所有已登记专项共用后端状态标签的显示规则，默认折叠避免多标签撑高卡片 -->
      <div v-if="allTags.length > 0" class="user-info-tags">
        <a-tag
          v-for="(tag, index) in visibleTags"
          :key="index"
          :bordered="false"
          :title="tag.text"
          class="info-tag"
          :color="tag.color"
        >
          {{ tag.text }}
        </a-tag>
        <button
          v-if="hiddenTagCount > 0"
          type="button"
          class="tags-toggle"
          :aria-expanded="tagsExpanded"
          @click="tagsExpanded = !tagsExpanded"
        >
          {{ tagsExpanded ? t('core.scripts.collapseTags') : `+${hiddenTagCount}` }}
        </button>
      </div>
    </div>

    <div class="user-controls">
      <SettingToggleButton
        v-if="user.statusBinding"
        class="status-button"
        size="small"
        :model-value="Boolean(user.info.enabled)"
        @change="handleToggleUserStatus(user)"
      />
      <a-button type="text" size="small" class="user-edit-button" @click="handleEditUser(user)">
        <template #icon>
          <EditOutlined />
        </template>
        {{ t('core.comp.edit') }}
      </a-button>
      <a-button
        type="text"
        size="small"
        class="user-delete-button"
        :title="t('core.comp.delete')"
        :aria-label="t('core.comp.delete')"
        @click="handleDeleteUser(user)"
      >
        <template #icon>
          <DeleteOutlined />
        </template>
      </a-button>
    </div>
  </div>
</template>
<style scoped src="./scriptUserRow.css"></style>
<style scoped src="./scriptListDrag.css"></style>
