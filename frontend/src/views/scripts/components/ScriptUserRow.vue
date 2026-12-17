<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { DeleteOutlined, EditOutlined, EllipsisOutlined } from '@ant-design/icons-vue'
import SettingToggleButton from '@/components/SettingToggleButton.vue'
import { useConfirm } from '@/composables/useConfirm'
import { parseStatusTagList } from '@/composables/useStatusTag'
import type { ScriptListItem, ScriptListUser } from '../scriptListModel'
import { getUserConfigSummary } from '../scriptListPresentation'
const props = defineProps<{
  script: ScriptListItem
  user: ScriptListUser
  accountExpanded: boolean
  passwordExpanded: boolean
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
const copyAndExpand = async (user: ScriptListUser, kind: 'account' | 'password', value: string) => {
  emit('toggleDisclosure', user.id, kind)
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
const handleUserIdClick = (user: ScriptListUser) =>
  copyAndExpand(user, 'account', user.info.id || '')
const handlePasswordClick = (user: ScriptListUser) =>
  copyAndExpand(user, 'password', user.info.password || '')
const handleEditUser = (user: ScriptListUser) => emit('edit', user)
const handleToggleUserStatus = (user: ScriptListUser) => emit('toggleStatus', user)
// 删除收在「更多」里，点了再二次确认
const handleDeleteUser = (user: ScriptListUser) => {
  void confirm({
    tone: 'danger',
    title: t('core.comp.deleteThisUser'),
    description: t('core.comp.thisCannotBeUndone'),
    okText: t('core.comp.ok'),
    cancelText: t('core.comp.cancel'),
    onOk: () => props.deleteUser(user),
  })
}
// 获取账号ID显示文本
const getUserIdDisplayText = (user: ScriptListUser): string => {
  const userIdValue = user.info.id || ''

  if (props.accountExpanded) {
    // 展开状态：显示完整内容或未设置
    return userIdValue ? `账号: ${userIdValue}` : '账号: 未设置'
  } else {
    // 隐藏状态：只显示标题
    return '账号'
  }
}

// 获取密码显示文本
const getPasswordDisplayText = (user: ScriptListUser): string => {
  const passwordValue = user.info.password || ''

  if (props.passwordExpanded) {
    // 展开状态：显示完整内容或未设置
    return passwordValue ? `密码: ${passwordValue}` : '密码: 未设置'
  } else {
    // 隐藏状态：只显示标题
    return '密码'
  }
}
</script>
<template>
  <div :key="user.id" class="user-item" :class="{ 'is-disabled': user.info.enabled === false }">
    <span
      class="user-drag-handle"
      :title="t('core.comp.dragReorder')"
      :aria-label="t('core.comp.dragReorder')"
    >
      <span class="script-drag-dots" aria-hidden="true"></span>
    </span>
    <div class="user-info">
      <div class="user-details-row">
        <div class="user-name-section">
          <span class="user-name">{{ user.info.name }}</span>
          <a-tag v-if="user.showAccount" class="clickable-tag" @click="handleUserIdClick(user)">
            {{ getUserIdDisplayText(user) }}
          </a-tag>

          <a-tag
            v-if="user.info.password !== undefined"
            class="clickable-tag"
            @click="handlePasswordClick(user)"
          >
            {{ getPasswordDisplayText(user) }}
          </a-tag>

          <span v-if="getUserConfigSummary(user)" class="user-config-summary">
            {{ getUserConfigSummary(user) }}
          </span>
        </div>

        <!-- 所有已登记专项共用后端状态标签的显示规则 -->
        <div class="user-info-tags">
          <!-- 直接使用后端提供的Tag字段 -->
          <a-tag
            v-for="(tag, index) in parseStatusTagList(user.info.tags)"
            :key="index"
            :title="tag.text"
            :class="['info-tag']"
            :color="tag.color"
          >
            {{ tag.text }}
          </a-tag>
        </div>
      </div>
    </div>

    <div class="user-controls">
      <SettingToggleButton
        v-if="user.statusBinding"
        class="status-button"
        size="middle"
        :model-value="Boolean(user.info.enabled)"
        @change="handleToggleUserStatus(user)"
      />
      <a-button type="default" size="middle" class="app-tonal-button" @click="handleEditUser(user)">
        <template #icon>
          <EditOutlined />
        </template>
        {{ t('core.comp.edit') }}
      </a-button>
      <a-dropdown :trigger="['click']" placement="bottomRight">
        <a-button type="text" size="middle" :aria-label="t('core.comp.more')">
          <template #icon>
            <EllipsisOutlined />
          </template>
        </a-button>
        <template #overlay>
          <a-menu>
            <a-menu-item key="delete" danger @click="handleDeleteUser(user)">
              <DeleteOutlined />
              {{ t('core.comp.delete') }}
            </a-menu-item>
          </a-menu>
        </template>
      </a-dropdown>
    </div>
  </div>
</template>
<style scoped src="./scriptUserRow.css"></style>
<style scoped src="./scriptListDrag.css"></style>
