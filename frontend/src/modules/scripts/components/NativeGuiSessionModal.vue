<script setup lang="ts">
import { computed } from 'vue'
import { EyeOutlined, SettingOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import { AppModal } from '@/shared/ui'

/**
 * 通用配置编辑页的原生 GUI 会话弹窗。
 *
 * 挂载在 ConfigEditShell 的 #overlay 插槽中，避开 ConfigLockPanel 的 inert/disabled，
 * 并通过 AppModal 的 nested 层级（1050）保留顶部 32px Electron 标题栏与窗控可点击，
 * 同时覆盖配置恢复等默认层弹窗。
 */
const props = withDefaults(
  defineProps<{
    /** 当前原生 GUI 会话类型；null 时关闭弹窗 */
    mode: 'config' | 'view' | null
    /** 是否正在保存或关闭会话 */
    stopping?: boolean
    /** 当前编辑对象副标题（如脚本类型与账号/托管名称） */
    subtitle?: string
    /** 可重试的收尾错误提示（展示在弹窗内，避免被嵌套遮罩压暗） */
    error?: string | null
  }>(),
  {
    stopping: false,
    subtitle: undefined,
    error: null,
  }
)

const emit = defineEmits<{
  finish: []
}>()

const { t } = useI18n()

const open = computed(() => props.mode !== null)
const isView = computed(() => props.mode === 'view')
const icon = computed(() => (isView.value ? EyeOutlined : SettingOutlined))
const title = computed(() =>
  isView.value ? t('core.edit.nativeSessionViewingTitle') : t('core.edit.configuring')
)
const description = computed(() =>
  isView.value
    ? t('core.edit.nativeGuiSession.viewDescription')
    : t('core.edit.nativeGuiSession.configDescription')
)
const actionText = computed(() =>
  isView.value ? t('core.edit.nativeSessionClose') : t('core.scripts.mask.saveConfig')
)
const statusText = computed(() =>
  isView.value
    ? t('core.edit.nativeGuiSession.closingView')
    : t('core.edit.nativeGuiSession.saving')
)

function handleFinish() {
  if (props.stopping) return
  emit('finish')
}
</script>

<template>
  <AppModal
    :open="open"
    size="sm"
    :layer="isView ? 'nested' : 'default'"
    scroll="body"
    footer="custom"
    :icon="icon"
    :title="title"
    :subtitle="subtitle"
    :closable="false"
    :keyboard="false"
    :mask-closable="false"
    :submitting="stopping"
    wrap-class-name="native-gui-session-modal-wrap"
  >
    <p class="native-gui-session-desc">{{ description }}</p>
    <a-alert
      v-if="error"
      class="native-gui-session-error"
      type="error"
      show-icon
      :message="error"
    />
    <span v-if="stopping" class="native-gui-session-sr-status" role="status" aria-live="polite">
      {{ statusText }}
    </span>

    <template #footer>
      <div class="native-gui-session-footer">
        <a-button type="primary" :loading="stopping" :disabled="stopping" @click="handleFinish">
          {{ actionText }}
        </a-button>
      </div>
    </template>
  </AppModal>
</template>

<style scoped>
.native-gui-session-desc {
  margin: 0;
  padding-left: 40px;
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.native-gui-session-error {
  margin-top: 12px;
  margin-left: 40px;
}

.native-gui-session-footer {
  display: flex;
  justify-content: flex-end;
}

.native-gui-session-sr-status {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@media (max-width: 480px) {
  .native-gui-session-desc {
    padding-left: 0;
  }

  .native-gui-session-error {
    margin-left: 0;
  }
}
</style>
