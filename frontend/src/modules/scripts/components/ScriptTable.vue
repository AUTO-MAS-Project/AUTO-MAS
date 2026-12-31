<template>
  <div class="scripts-grid">
    <!-- 使用vuedraggable包装脚本列表 -->
    <draggable
      v-model="localScripts"
      item-key="id"
      :animation="200"
      :disabled="props.searching"
      ghost-class="script-ghost"
      chosen-class="script-chosen"
      drag-class="script-drag"
      handle=".script-drag-handle"
      class="draggable-scripts"
      @end="onScriptDragEnd"
    >
      <template #item="{ element: script }">
        <div :key="script.id" class="script-wrapper">
          <a-card
            :hoverable="false"
            class="script-card app-page-surface"
            :class="{ 'is-collapsed': isUsersCollapsed(script.id) }"
            :body-style="{ padding: '0', display: 'flex', flexDirection: 'column', flex: '1' }"
          >
            <!-- 脚本头部信息 -->
            <ScriptCardHeader
              :script="script"
              :configuring="props.configuringScriptIds.has(script.id)"
              :collapsed="isUsersCollapsed(script.id)"
              :searching="props.searching"
              :copying-script-id="props.copyingScriptId"
              @action="handleCardAction"
              @toggle-users="toggleUsersCollapsed"
            />

            <a-alert
              v-if="script.usersLoadError"
              class="users-load-error"
              type="error"
              show-icon
              :message="t('core.apiErrors.userLoadRetry', { reason: script.usersLoadError })"
            >
              <template #action>
                <a-button
                  size="small"
                  :loading="props.retryingUsers?.has(script.id)"
                  @click="emit('retryUsers', script.id)"
                >
                  {{ t('core.apiErrors.retry') }}
                </a-button>
              </template>
            </a-alert>

            <!-- 用户列表与底部添加入口 -->
            <div v-if="!isUsersCollapsed(script.id)" class="users-section">
              <draggable
                v-if="script.users && script.users.length > 0"
                v-model="script.users"
                item-key="id"
                :animation="200"
                :disabled="props.searching"
                ghost-class="user-ghost"
                chosen-class="user-chosen"
                drag-class="user-drag"
                handle=".user-drag-handle"
                class="users-list"
                @end="onUserDragEnd(script)"
              >
                <template #item="{ element: user }">
                  <ScriptUserRow
                    :user="user"
                    :script="script"
                    :can-reorder="script.users.length > 1 && !props.searching"
                    :account-expanded="expandedUserIds.has(user.id)"
                    :password-expanded="expandedUserPasswords.has(user.id)"
                    @toggle-disclosure="toggleDisclosure"
                    @edit="emit('editUser', $event)"
                    :delete-user="props.deleteUser"
                    @toggle-status="emit('toggleUserStatus', $event)"
                  />
                </template>
              </draggable>

              <div v-else-if="!script.usersLoadError" class="empty-users">
                <span class="empty-users-text">{{ t('core.scripts.empty.noUsers') }}</span>
                <a-button
                  type="text"
                  size="small"
                  class="inline-add-user"
                  @click="emit('addUser', script)"
                >
                  <template #icon><PlusOutlined /></template>
                  {{ t('core.comp.addUser') }}
                </a-button>
              </div>

              <a-button
                v-if="script.users && script.users.length > 0"
                type="text"
                size="small"
                class="add-user-footer"
                @click="emit('addUser', script)"
              >
                <template #icon><PlusOutlined /></template>
                {{ t('core.comp.addUser') }}
              </a-button>
            </div>
          </a-card>
        </div>
      </template>
    </draggable>
  </div>
</template>
<script setup lang="ts">
import ScriptCardHeader, {
  type ScriptCardAction,
} from '@/modules/scripts/components/ScriptCardHeader.vue'
import ScriptUserRow from '@/modules/scripts/components/ScriptUserRow.vue'
import { PlusOutlined } from '@ant-design/icons-vue'
import { computed, ref, watch } from 'vue'
import { useStorage } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { useConfirm } from '@/shared/composables/useConfirm'
import draggable from 'vuedraggable'
import type { ScriptListItem, ScriptListUser } from '@/modules/scripts/scriptListModel'
import { useScriptApi } from '@/core/scripts/useScriptApi'
import { useUserApi } from '@/core/scripts/useUserApi'
const { t } = useI18n()
const { confirm } = useConfirm()
const { reorderScript } = useScriptApi()
const { reorderUser } = useUserApi()
interface Props {
  scripts: ScriptListItem[]
  configuringScriptIds: ReadonlySet<string>
  copyingScriptId?: string | null
  searching?: boolean
  retryingUsers?: ReadonlySet<string>
  deleteUser: (user: ScriptListUser) => void | Promise<unknown>
}

interface Emits {
  (e: 'retryUsers', scriptId: string): void
  (e: 'edit', script: ScriptListItem): void

  (e: 'delete', script: ScriptListItem): void

  (e: 'copy', script: ScriptListItem): void

  (e: 'addUser', script: ScriptListItem): void

  (e: 'editUser', user: ScriptListUser): void

  (e: 'startConfig', script: ScriptListItem, operation: 'config' | 'view'): void

  (e: 'toggleUserStatus', user: ScriptListUser): void

  (e: 'scriptsReordered', scripts: ScriptListItem[]): void
}

const props = defineProps<Props>()

const emit = defineEmits<Emits>()

// 本地脚本列表状态
const localScripts = ref<ScriptListItem[]>([])

// 脚本用户列表收起状态 - 持久化到 localStorage，切换页面后仍保持
const COLLAPSED_SCRIPTS_STORAGE_KEY = 'scripts.collapsedScriptIds'

const collapsedScriptIds = useStorage<Set<string>>(
  COLLAPSED_SCRIPTS_STORAGE_KEY,
  new Set(),
  undefined,
  {
    serializer: {
      read: raw => {
        const parsed: unknown = JSON.parse(raw)
        return new Set(
          Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === 'string') : []
        )
      },
      write: ids => JSON.stringify([...ids]),
    },
    writeDefaults: false,
    listenToStorageChanges: false,
    flush: 'sync',
    // 存储不可用时仍保持当前会话内的展开/折叠。
    onError: () => {},
  }
)

const isUsersCollapsed = (scriptId: string) =>
  !props.searching && collapsedScriptIds.value.has(scriptId)

const allCollapsed = computed(
  () =>
    localScripts.value.length > 0 && localScripts.value.every(script => isUsersCollapsed(script.id))
)

// 账号信息展开状态管理 - 使用用户ID作为key
const expandedUserIds = ref<Set<string>>(new Set())

const expandedUserPasswords = ref<Set<string>>(new Set())

const handleDelete = (script: ScriptListItem) => {
  emit('delete', script)
}

const handleDeleteConfirm = (script: ScriptListItem) => {
  void confirm({
    tone: 'danger',
    title: t('core.comp.deleteThisScript'),
    description: t('core.comp.thisCannotBeUndone2'),
    okText: t('core.comp.ok'),
    cancelText: t('core.comp.cancel'),
    onOk: () => handleDelete(script),
  })
}

const toggleUsersCollapsed = (scriptId: string) => {
  const next = new Set(collapsedScriptIds.value)
  if (next.has(scriptId)) {
    next.delete(scriptId)
  } else {
    next.add(scriptId)
  }
  collapsedScriptIds.value = next
}

const collapseAllUsers = () => {
  collapsedScriptIds.value = new Set(localScripts.value.map(script => script.id))
}

const expandAllUsers = () => {
  collapsedScriptIds.value = new Set()
}

const toggleAllUsers = () => {
  if (props.searching || localScripts.value.length === 0) return
  if (allCollapsed.value) expandAllUsers()
  else collapseAllUsers()
}

const onScriptDragEnd = async () => {
  if (props.searching) return
  const scriptIds = localScripts.value.map(s => s.id)
  const success = await reorderScript(scriptIds)
  if (success) {
    emit('scriptsReordered', localScripts.value)
  }
}

const onUserDragEnd = async (script: ScriptListItem) => {
  if (props.searching) return
  const userIds = script.users.map(u => u.id)
  await reorderUser(script.id, userIds)
}
// 监听 props 变化，更新本地状态。只关心数组引用（增删、父级回写的新顺序），
// 不能 deep：父级改共享对象（启停用户、删用户）时会用未重排的父数组把拖拽顺序覆盖回去
watch(
  () => props.scripts,
  newScripts => {
    localScripts.value = [...newScripts]
  },
  { immediate: true }
)
defineExpose({ collapseAllUsers, expandAllUsers, toggleAllUsers, allCollapsed })
const toggleDisclosure = (userId: string, kind: 'account' | 'password') => {
  const set = kind === 'account' ? expandedUserIds.value : expandedUserPasswords.value
  if (set.has(userId)) set.delete(userId)
  else set.add(userId)
}
const handleCardAction = (action: ScriptCardAction, script: ScriptListItem) => {
  switch (action) {
    case 'startConfig':
    case 'viewConfig':
      emit('startConfig', script, action === 'viewConfig' ? 'view' : 'config')
      break
    case 'edit':
      emit('edit', script)
      break
    case 'addUser':
      emit('addUser', script)
      break
    case 'copy':
      emit('copy', script)
      break
    case 'delete':
      handleDeleteConfirm(script)
      break
  }
}
</script>
<style scoped src="@/modules/scripts/components/scriptListDrag.css"></style>
<style scoped>
.users-load-error {
  margin: 0 14px 12px;
}

.scripts-grid {
  width: 100%;
  container-type: inline-size;
  padding-bottom: 16px;
}

.draggable-scripts {
  width: 100%;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  align-items: stretch;
  max-width: 820px;
  margin-inline: auto;
}

/* 依据内容区可用宽度切换双列，兼顾侧栏宽度、分屏与桌面宽屏 */
@container (min-width: 960px) {
  .draggable-scripts {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 18px 20px;
    max-width: 1840px;
  }
}

@container (min-width: 960px) and (max-width: 1080px) {
  .draggable-scripts {
    gap: 16px;
  }
}

.script-wrapper {
  min-width: 0;
  cursor: auto;
}

.script-ghost {
  opacity: 0.55 !important;
}

.script-ghost .script-card {
  border-style: dashed !important;
  border-color: var(--ant-color-primary) !important;
  box-shadow: none !important;
}

.script-chosen {
  cursor: move !important;
}

.script-drag {
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.2);
  z-index: 1000;
  opacity: 1 !important;
  cursor: all-scroll !important;
}

.script-drag .script-card {
  opacity: 1 !important;
  transition: none !important;
}

.users-section {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0 14px 10px;
  min-width: 0;
}

.users-list {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.user-ghost {
  opacity: 0.5 !important;
}

.user-chosen {
  cursor: move !important;
}

.user-drag {
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.15);
  z-index: 999;
  opacity: 1 !important;
  cursor: all-scroll !important;
}

.script-card {
  overflow: hidden;
  height: 100%;
  display: flex;
  flex-direction: column;
  border-radius: 15px;
  border: 1px solid var(--ant-color-border-secondary);
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025);
  transition:
    background-color 0.2s ease,
    backdrop-filter 0.2s ease,
    box-shadow 0.16s ease,
    border-color 0.16s ease;
}

.script-card.app-page-surface:is(:hover, :has(:focus-visible), :has(.ant-dropdown-open)) {
  border-color: color-mix(in srgb, var(--ant-color-primary) 34%, var(--ant-color-border));
  box-shadow:
    0 8px 24px -16px color-mix(in srgb, var(--ant-color-primary) 42%, transparent),
    0 1px 2px rgba(15, 23, 42, 0.04);
}

/* 带背景图的外观下，没被鼠标指着、里面也没有键盘焦点和展开菜单的托管卡片几乎透明，
   把背景图露出来；鼠标移上去恢复成皮肤设定的不透明度和毛玻璃。 */
html.appearance-background-custom
  .script-card:not(:hover):not(:has(:focus-visible)):not(:has(.ant-dropdown-open)) {
  background-color: color-mix(in srgb, var(--app-appearance-surface-bg) 25%, transparent);
  -webkit-backdrop-filter: none;
  backdrop-filter: none;
  box-shadow: none;
}

.empty-users {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border: 1px dashed var(--ant-color-border);
  border-radius: 10px;
}

.empty-users-text {
  font-size: 12.5px;
  color: var(--ant-color-text-tertiary);
}

.inline-add-user {
  height: 28px;
  padding-inline: 8px;
  border-radius: 7px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
}

.inline-add-user:hover {
  background: var(--ant-color-primary-bg-hover);
}

.add-user-footer {
  align-self: flex-start;
  margin-top: auto;
  height: 26px;
  margin-left: 2px;
  padding-inline: 7px;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 500;
  color: var(--ant-color-text-tertiary);
}

.add-user-footer:hover {
  color: var(--ant-color-primary);
  background: var(--ant-color-fill-tertiary);
}

@media (max-width: 720px) {
  .draggable-scripts {
    gap: 12px;
  }

  .users-section {
    padding: 0 12px 10px;
  }
}
</style>
