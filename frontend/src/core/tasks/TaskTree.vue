<template>
  <div class="task-tree-container">
    <div v-if="taskData.length === 0" class="empty-state">
      <NoData :image-style="{ height: '80px' }" :description="false" />
    </div>
    <a-collapse v-else v-model:active-key="expandedScripts">
      <a-collapse-panel v-for="script in taskData" :key="script.script_id">
        <template #header>
          <div class="script-header">
            <div class="script-info">
              <span class="script-name">{{ script.name }}</span>
              <TaskSessionTag v-if="script.session" :session="script.session" />
              <span v-if="script.user_list && script.user_list.length > 0" class="user-count">
                {{ t('core.comp.scriptUserCount', { n: script.user_list.length }) }}
              </span>
            </div>
            <a-tag :color="getStatusColor(script.status)" size="small" class="status-tag">
              {{ statusLabel(script.status) }}
            </a-tag>
          </div>
        </template>
        <a-flex v-if="isWaitingWithoutUsers(script)" justify="space-between" align="center">
          <span>{{ t('core.scheduler.overview.userNotLoaded') }}</span>
          <a-tag :color="getStatusColor('等待')" class="status-tag">{{
            t('core.status.waiting')
          }}</a-tag>
        </a-flex>
        <a-typography-text v-else-if="!script.user_list?.length" type="secondary">
          {{ t('core.comp.noUsersYet') }}
        </a-typography-text>
        <a-list v-else size="small">
          <a-list-item v-for="user in script.user_list" :key="user.user_id">
            <span class="user-name">{{ user.name }}</span>
            <a-tag :color="getStatusColor(user.status)" class="status-tag">
              {{ statusLabel(user.status) }}
            </a-tag>
          </a-list-item>
        </a-list>
      </a-collapse-panel>
    </a-collapse>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { ref, watch } from 'vue'

import type { TaskSessionView } from '@/core/websocket/types'
import TaskSessionTag from './TaskSessionTag.vue'
import { useStatusLabel } from '@/core/i18n/status'
import { isWaitingWithoutUsers } from './taskTreePresentation'

const { t } = useI18n()

const logger = window.electronAPI.getLogger('任务树组件')

const statusLabel = useStatusLabel()

interface User {
  user_id: string
  status: string
  name: string
}

interface Script {
  script_id: string
  status: string
  name: string
  user_list: User[]
  session?: TaskSessionView
}

interface Props {
  taskData: Script[]
}

const props = defineProps<Props>()

const expandedScripts = ref<string[]>([])

// “停止”单独出现时沿用中性状态，复合状态仍按下方优先级匹配。
const getStatusColor = (status: string) => {
  if (status === '停止') return 'default'
  if (/成功|完成/.test(status)) return 'green'
  if (/失败|错误|异常/.test(status)) return 'red'
  if (/等待|排队|挂起/.test(status)) return 'orange'
  if (/进行|执行|运行/.test(status)) return 'blue'
  if (/暂停|停止/.test(status)) return 'gray'

  return 'default'
}

const updateExpandedScripts = () => {
  expandedScripts.value = props.taskData.map(script => script.script_id)
}

// 展开状态只跟脚本集合有关，只监听脚本 id 列表；用户状态每秒都在变，不必整棵 deep 监听
watch(
  () => props.taskData.map(script => script.script_id),
  (newScriptIds, oldScriptIds) => {
    if (newScriptIds.length === 0) return
    const oldIdSet = new Set(oldScriptIds ?? [])
    const hasNewScripts = newScriptIds.some(id => !oldIdSet.has(id))
    if (hasNewScripts || oldScriptIds?.length !== newScriptIds.length) {
      logger.debug(`脚本列表变化: ${oldScriptIds?.length ?? 0} -> ${newScriptIds.length}`)
      updateExpandedScripts()
    }
  },
  { immediate: true }
)

defineExpose({
  expandAll: updateExpandedScripts,
  collapseAll: () => {
    expandedScripts.value = []
  },
  updateExpandedScripts,
})
</script>

<style scoped>
.task-tree-container {
  width: 100%;
  height: 100%;
}

.script-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.script-info {
  display: flex;
  flex-wrap: wrap;
  min-width: 0;
  overflow-wrap: anywhere;
  align-items: center;
  gap: 8px;
  flex: 1;
}

.script-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--ant-color-text);
  word-break: break-word;
}

.user-count {
  font-size: 12px;
  color: var(--ant-color-text-tertiary);
  font-weight: normal;
}

.user-name {
  flex: 1;
  font-size: 14px;
  color: var(--ant-color-text);
  word-break: break-word;
  font-weight: 500;
}

/* 响应式设计 */
@media (max-width: 768px) {
  .script-name {
    font-size: 14px;
  }

  .user-count {
    font-size: 11px;
  }

  .user-name {
    font-size: 13px;
  }
}

.status-tag {
  /* 防止标签内容变化时的布局抖动 */
  min-width: 40px;
  text-align: center;
}

/* 空状态样式 */
.empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  min-height: 200px;
  text-align: center;
}
</style>
