<template>
  <NativeGuiSessionModal
    :mode="
      nativeConfig.showViewMask.value ? 'view' : nativeConfig.showConfigMask.value ? 'config' : null
    "
    :subtitle="configuringScript?.name"
    :stopping="nativeConfig.stopping.value"
    @finish="
      nativeConfig.currentSessionViewOnly.value
        ? nativeConfig.stopSession(true)
        : nativeConfig.saveSession()
    "
  />

  <!-- 主要内容 -->
  <PageHeader :title="t('core.scripts.title')" class="scripts-page-header">
    <template #meta>
      <span v-if="loadedOnce && scripts.length > 0" class="scripts-counts">
        {{ t('core.scripts.scriptCount', { count: scripts.length }, scripts.length) }} ·
        {{ t('core.scripts.userCount', { count: totalUserCount }, totalUserCount) }}
      </span>
      <DocLink :url="MAS_DOC_URLS.scripts" class="scripts-doc-link" />
    </template>
    <template #search>
      <a-input
        v-model:value="scriptSearchKeyword"
        allow-clear
        class="script-search app-tonal-input"
        :placeholder="t('core.scripts.searchPlaceholder')"
        :aria-label="t('core.scripts.searchAria')"
      >
        <template #prefix><SearchOutlined /></template>
      </a-input>
    </template>
    <template #actions>
      <a-space wrap>
        <a-button
          size="large"
          class="app-tonal-button scripts-toggle-all"
          :disabled="scripts.length === 0 || isSearching"
          :title="isSearching ? t('core.comp.expandUsersWhileSearching') : undefined"
          @click="scriptTableRef?.toggleAllUsers()"
        >
          <template #icon>
            <DownOutlined v-if="allCollapsed" />
            <UpOutlined v-else />
          </template>
          {{ allCollapsed ? t('core.scripts.expandAll') : t('core.scripts.collapseAll') }}
        </a-button>
        <a-button type="primary" size="large" class="link" @click="handleAddScript">
          <template #icon>
            <PlusOutlined />
          </template>
          {{ t('core.scripts.create.title') }}
        </a-button>
      </a-space>
    </template>
  </PageHeader>

  <a-alert
    v-if="scriptListError"
    type="error"
    show-icon
    :message="scriptListError"
    class="script-list-error"
  >
    <template #action>
      <a-button :loading="listLoading" @click="loadScripts">{{
        t('core.apiErrors.retry')
      }}</a-button>
    </template>
  </a-alert>

  <!-- 空状态 -->
  <!-- 增加 loadedOnce 条件，避免初始渲染时闪烁 -->
  <div v-if="listLoading && !scriptListError && scripts.length === 0" class="scripts-loading">
    <a-spin size="large" />
  </div>
  <div
    v-else-if="
      !scriptListError && !listLoading && !addLoading && loadedOnce && scripts.length === 0
    "
    class="empty-state"
  >
    <ScriptsEmptyState />
  </div>

  <div
    v-else-if="
      !scriptListError && !listLoading && !addLoading && loadedOnce && filteredScripts.length === 0
    "
    class="empty-state"
  >
    <NoData :description="t('core.scripts.empty.noMatch')">
      <a-button @click="scriptSearchKeyword = ''">{{ t('core.scripts.clearSearch') }}</a-button>
    </NoData>
  </div>

  <ScriptTable
    v-else
    ref="scriptTableRef"
    :scripts="filteredScripts"
    :searching="isSearching"
    :configuring-script-ids="configuringScriptIds"
    :copying-script-id="copyingScriptId"
    :retrying-users="retryingUsers"
    @retry-users="retryScriptUsers"
    @edit="handleEditScript"
    @copy="handleCopyScript"
    @delete="handleDeleteScript"
    @add-user="handleAddUser"
    @edit-user="handleEditUser"
    :delete-user="handleDeleteUser"
    @start-config="handleStartConfig"
    @toggle-user-status="handleToggleUserStatus"
    @scripts-reordered="handleScriptsReordered"
  />

  <ScriptCreateDialog
    v-model:open="scriptCreateVisible"
    :templates="templates"
    :submitting="addLoading || templateLoading"
    :template-loading="templateLoading"
    :template-error="templateError"
    :template-page="templatePage"
    :template-page-size="TEMPLATE_PAGE_SIZE"
    :template-total="templateTotal"
    :mfw-sources="mfwSources"
    :mfw-sources-loading="mfwSourcesLoading"
    :mfw-sources-error="mfwSourcesError"
    @request-templates="loadTemplates"
    @request-mfw-sources="loadMfwSources"
    @submit="handleSubmitScriptCreate"
  />
</template>

<script setup lang="ts">
import { TaskMode } from '@/api'

import { useI18n } from 'vue-i18n'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import NativeGuiSessionModal from '@/modules/scripts/components/NativeGuiSessionModal.vue'
import type { ConfigOperation } from '@/core/config/scriptConfig'
import { usePluginNativeGuiSession } from '@/modules/scripts/public/useNativeGuiSession'
import { message } from 'ant-design-vue'
import { DownOutlined, PlusOutlined, SearchOutlined, UpOutlined } from '@ant-design/icons-vue'
import ScriptTable from '@/modules/scripts/components/ScriptTable.vue'
import ScriptsEmptyState from '@/modules/scripts/components/ScriptsEmptyState.vue'
import { getApiErrorMessage } from '@/core/api/apiError'
import ScriptCreateDialog from '@/modules/scripts/components/ScriptCreateDialog.vue'
import type { ScriptListItem, ScriptListUser } from '@/modules/scripts/scriptListModel'
import type { TemplateRequest } from '@/modules/scripts/components/scriptCreateFlow'
import { useScriptEditorNavigation } from '@/modules/scripts/scriptEditorRoutes'
import { useScriptApi } from '@/core/scripts/useScriptApi'
import { getScriptUsers } from './public/users'
import { useScriptList } from '@/modules/scripts/useScriptList'
import { useUserApi } from '@/core/scripts/useUserApi'
import { onTaskRuntimeEvent } from '@/core/tasks/useTaskRuntimeState'
import {
  TEMPLATE_PAGE_SIZE,
  useTemplateApi,
  type ShareTemplateItem,
} from '@/modules/scripts/useTemplateApi'
import { useMaaFWEmbeddedApi, type ProjectSourceItem } from '@/core/plugins/useMaaFWEmbeddedApi'
import { Service } from '@/api/services/Service'
import DocLink from '@/core/ui/DocLink.vue'
import { PageHeader } from '@/shared/ui'
import { MAS_DOC_URLS } from '@/core/runtime/openExternal'
import { filterScriptsByKeyword } from '@/modules/scripts/scriptSearch'
import { useScriptCreation } from '@/modules/scripts/useScriptCreation'

const { t } = useI18n()
defineOptions({ name: 'ScriptsPage' })
const logger = window.electronAPI.getLogger('脚本管理')

const openEditor = useScriptEditorNavigation()
const { deleteScript } = useScriptApi()
const {
  scripts,
  loadedOnce,
  loadScripts,
  loading: listLoading,
  error: scriptListError,
} = useScriptList()
const retryingUsers = ref(new Set<string>())
const { updateUser, deleteUser } = useUserApi()
const { getShareTemplates, importScriptFromTemplate, error: templateError } = useTemplateApi()
const { listEmbeddedSources, cloneEmbedded } = useMaaFWEmbeddedApi()

const scriptSearchKeyword = ref('')
const isSearching = computed(() => Boolean(scriptSearchKeyword.value.trim()))
const filteredScripts = computed(() =>
  filterScriptsByKeyword(scripts.value, scriptSearchKeyword.value)
)
const scriptTableRef = ref<InstanceType<typeof ScriptTable> | null>(null)
const totalUserCount = computed(() =>
  scripts.value.reduce((total, script) => total + script.users.length, 0)
)
const allCollapsed = computed(() => Boolean(scriptTableRef.value?.allCollapsed))
// 增加：标记是否已经完成过一次脚本列表加载（成功或失败都算一次）
const scriptCreateVisible = ref(false)
const templates = ref<ShareTemplateItem[]>([])
const templatePage = ref(1)
const templateTotal = ref(0)
let templateRequestId = 0
const templateLoading = ref(false)
// 新建 MFW 脚本第二步「复用已有脚本的项目」的候选：有健康副本的 MFW / M9A 脚本
const mfwSources = ref<ProjectSourceItem[]>([])
const mfwSourcesLoading = ref(false)
const mfwSourcesError = ref<string | null>(null)

const nativeConfig = usePluginNativeGuiSession()
const configuringScript = ref<ScriptListItem | null>(null)
const configuringScriptIds = computed(
  () =>
    new Set(
      nativeConfig.taskId.value && configuringScript.value ? [configuringScript.value.id] : []
    )
)
watch(nativeConfig.taskId, id => {
  if (!id) configuringScript.value = null
})
onBeforeRouteLeave(() => nativeConfig.stopSession(true))
onUnmounted(() => void nativeConfig.dispose())

async function handleStartConfig(script: ScriptListItem, operation: ConfigOperation) {
  if (!script.configActions?.includes(operation)) return
  if (await nativeConfig.startConfig(script.id, 'default', operation))
    configuringScript.value = script
}

// 定时队列等别处发起的任务结束后，用户的代理状态已在后端更新，防抖后重新拉一次列表；
// removed 是断线期间结束、没收到完成通知的任务
const TASK_COMPLETED_RELOAD_DELAY_MS = 1000
let taskCompletedReloadTimer: ReturnType<typeof setTimeout> | undefined
let disposeTaskRuntimeListener: (() => void) | undefined

onMounted(() => {
  loadScripts()
  disposeTaskRuntimeListener = onTaskRuntimeEvent(event => {
    const ended =
      event.type === 'removed' ||
      (event.type === 'completed' && event.state.mode !== 'ScriptConfig')
    if (!ended) return
    clearTimeout(taskCompletedReloadTimer)
    taskCompletedReloadTimer = setTimeout(() => void loadScripts(), TASK_COMPLETED_RELOAD_DELAY_MS)
  })
})

// 离开页面时释放全部配置会话订阅并清掉超时定时器，不会在其他页面弹出提示
onUnmounted(() => {
  disposeTaskRuntimeListener?.()
  clearTimeout(taskCompletedReloadTimer)
})

const retryScriptUsers = async (scriptId: string) => {
  const script = scripts.value.find(item => item.id === scriptId)
  if (!script || retryingUsers.value.has(scriptId)) return
  retryingUsers.value.add(scriptId)
  try {
    const result = await getScriptUsers(scriptId)
    // 整体刷新或删除后，旧的重试结果不再属于当前列表。
    if (!scripts.value.includes(script)) return
    script.users = result.users
    script.usersLoadError = result.error
  } finally {
    retryingUsers.value.delete(scriptId)
  }
}

const handleAddScript = () => {
  scriptCreateVisible.value = true
}

// 拖拽排序已写回后端，父级列表同步成新顺序，否则后续共享对象改动会把顺序弹回去
const handleScriptsReordered = (reordered: ScriptListItem[]) => {
  scripts.value = [...reordered]
}

const {
  addLoading,
  copyingScriptId,
  submit: handleSubmitScriptCreate,
  copy: handleCopyScript,
  createUser: handleAddUser,
} = useScriptCreation({
  reloadScripts: () => loadScripts(),
  closeDialog: () => {
    scriptCreateVisible.value = false
  },
  importTemplate: importScriptFromTemplate,
  cloneProject: cloneEmbedded,
})

const loadMfwSources = async () => {
  mfwSourcesLoading.value = true
  mfwSourcesError.value = null
  try {
    mfwSources.value = await listEmbeddedSources()
  } catch (error) {
    // 读失败不能伪装成「没有可复用的脚本」：对话框按错误态显示原因与重试
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`加载可复用的 MFW 脚本失败: ${errorMsg}`)
    mfwSources.value = []
    mfwSourcesError.value = t('core.scripts.toast.mfwSourcesFailed', { error: errorMsg })
  } finally {
    mfwSourcesLoading.value = false
  }
}

const loadTemplates = async (query: TemplateRequest = { page: 1, keyword: '' }) => {
  const requestId = ++templateRequestId
  templateLoading.value = true
  try {
    const result = await getShareTemplates({
      page: query.page,
      pageSize: TEMPLATE_PAGE_SIZE,
      keyword: query.keyword,
    })
    // 快速改关键字时请求可能乱序返回，只认最后一次
    if (requestId !== templateRequestId) return
    templates.value = result.items
    templatePage.value = result.page
    templateTotal.value = result.total
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`加载模板列表失败: ${errorMsg}`)
  } finally {
    if (requestId === templateRequestId) templateLoading.value = false
  }
}

const handleEditScript = (script: ScriptListItem) => {
  openEditor(script.type, 'script', { id: script.id })
}

const handleDeleteScript = async (script: ScriptListItem) => {
  const result = await deleteScript(script.id)
  if (result) {
    // 后端已删除，本地直接移除即可，不必整份重拉
    scripts.value = scripts.value.filter(item => item.id !== script.id)
  }
}

const handleEditUser = (user: ScriptListUser) => {
  const script = scripts.value.find(item => item.id === user.scriptId)
  if (script) {
    openEditor(script.type, 'user', { scriptId: script.id, userId: user.id })
  } else {
    message.error(t('core.scripts.toast.scriptNotFound'))
  }
}

const handleDeleteUser = async (user: ScriptListUser) => {
  // 从用户数据中找到对应的脚本
  const script = scripts.value.find(s => s.id === user.scriptId)
  if (!script) {
    message.error(t('core.scripts.toast.scriptNotFound'))
    return
  }

  const result = await deleteUser(script.id, user.id)
  if (result) {
    // 删除成功后，从本地数据中移除用户
    const userIndex = script.users.findIndex(u => u.id === user.id)
    if (userIndex > -1) {
      script.users.splice(userIndex, 1)
    }
  }
}

const handleToggleUserStatus = async (user: ScriptListUser) => {
  try {
    // 找到该用户对应的脚本
    const script = scripts.value.find(s => s.id === user.scriptId)
    if (!script) {
      message.error(t('core.scripts.toast.scriptNotFound'))
      return
    }
    const newStatus = !user.info.enabled

    const binding = user.statusBinding
    if (!binding) return
    const result = await updateUser(script.id, user.id, {
      [binding.group]: { [binding.field]: newStatus },
    })

    if (result) {
      message.success(t('core.scripts.toast.userStatusUpdated'))
      // 更新本地用户状态
      user.info.enabled = newStatus
    }
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`更新用户状态失败: ${errorMsg}`)
    message.error(t('core.scripts.toast.userStatusFailed', { error: errorMsg }))
  }
}
</script>

<style scoped>
.scripts-page-header {
  gap: 12px;
}

.scripts-counts {
  font-size: 13.5px;
  color: var(--ant-color-text-secondary);
  white-space: nowrap;
}

.scripts-doc-link {
  width: 28px;
  height: 28px;
  font-size: 15px;
  color: var(--ant-color-text-tertiary);
}

.scripts-doc-link:hover {
  color: var(--ant-color-primary);
}

.scripts-toggle-all {
  border-radius: 10px;
}

.script-list-error {
  margin-bottom: 16px;
}

.link {
  display: inline-flex;
  align-items: center;
  border-radius: 10px;
}

.link .anticon {
  margin-right: 8px;
}

.scripts-loading,
.empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  height: calc(100vh - 200px);
  text-align: center;
}

.script-search {
  width: 100%;
  max-width: 268px;
  border-radius: 10px;
}

@media (max-width: 720px) {
  .scripts-counts {
    font-size: 12.5px;
  }

  .script-search {
    max-width: 100%;
  }
}
</style>
