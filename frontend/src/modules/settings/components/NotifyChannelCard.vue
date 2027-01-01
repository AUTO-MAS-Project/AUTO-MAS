<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { NotifyChannelOut } from '@/api/models/NotifyChannelOut'
import { normalizeGroup } from '../notifyChannelView'
import { channelIcon, channelIconColor } from './notifyChannelIcons'

const props = defineProps<{
  channel: NotifyChannelOut
  /** card = 已启用卡片（含自定义 Webhook 卡片）；row = 未启用行 */
  variant: 'card' | 'row'
  /** 状态文案：已启用 / 未启用 / 未绑定 / {n} 条 */
  stateText: string
  /** 状态圆点颜色：绿点或灰点（自定义 Webhook 用灰点） */
  stateActive: boolean
  /** 非敏感摘要；空串时不渲染摘要行 */
  summary: string
}>()

const emit = defineEmits<{ open: [key: string] }>()

const { t } = useI18n()

const icon = computed(() => channelIcon(props.channel.icon))
const iconColor = computed(() => channelIconColor(props.channel.icon))
const hintText = computed(() =>
  props.channel.customBlock === 'webhook_list'
    ? t('core.setting.notify.manage')
    : t('core.setting.notify.configure')
)
</script>

<template>
  <a-button v-if="variant === 'row'" block class="chan-row" @click="emit('open', channel.key)">
    <span class="chan-icon sm" :style="{ '--c': iconColor, color: iconColor }">
      <component :is="icon" />
    </span>
    <span class="row-name">{{ t(channel.nameKey) }}</span>
    <a-badge status="default" :text="stateText" />
  </a-button>

  <a-button v-else block class="chan-card" @click="emit('open', channel.key)">
    <span class="chan-card-top">
      <span class="chan-icon" :style="{ '--c': iconColor, color: iconColor }">
        <component :is="icon" />
      </span>
      <span class="chan-name">{{ t(channel.nameKey) }}</span>
      <a-badge :status="stateActive ? 'success' : 'default'" :text="stateText" />
    </span>
    <a-tag v-if="normalizeGroup(channel.group) === 'custom'">{{
      t('core.setting.notify.customGroup')
    }}</a-tag>
    <span v-if="channel.descKey" class="chan-description">{{ t(channel.descKey) }}</span>
    <span v-if="summary" class="chan-summary" :title="summary">{{ summary }}</span>
    <span class="chan-hint">{{ hintText }} ›</span>
  </a-button>
</template>

<style scoped>
.chan-card {
  height: auto;
  min-height: 148px;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  padding: 14px 16px;
  text-align: left;
  white-space: normal;
}

.chan-card > .ant-tag {
  align-self: flex-start;
}

.chan-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.chan-icon {
  width: 28px;
  height: 28px;
  flex: 0 0 28px;
  border-radius: var(--ant-border-radius-sm);
  display: grid;
  place-items: center;
  font-size: 16px;
  background: color-mix(in srgb, var(--c) 12%, transparent);
}

.chan-icon.sm {
  width: 26px;
  height: 26px;
  flex: 0 0 26px;
  border-radius: var(--ant-border-radius-sm);
  font-size: 15px;
}

.chan-name {
  display: flex;
  flex: 1;
  min-width: 0;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 500;
  color: var(--ant-color-text);
}

.chan-summary {
  font-size: 12px;
  color: var(--ant-color-text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chan-description {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 19px;
}

.chan-hint {
  margin-top: auto;
  font-size: 12px;
  color: var(--ant-color-primary);
}

.chan-row {
  display: flex;
  align-items: center;
  gap: 10px;
  height: auto;
  min-height: 44px;
  text-align: left;
}

.row-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  color: var(--ant-color-text);
}
</style>
