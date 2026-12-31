<script setup lang="ts">
import { PauseCircleOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'

const emit = defineEmits<{ resume: [] }>()

const { t } = useI18n()
</script>

<template>
  <!-- 脚本运行期间主页动效自动暂停时的就地指示；点一下恢复到本轮任务结束为止 -->
  <a-button
    class="effects-paused-chip"
    shape="round"
    size="small"
    @pointerdown.stop
    @pointermove.stop
    @pointerup.stop
    @pointercancel.stop
    @click.stop="emit('resume')"
  >
    <template #icon><PauseCircleOutlined /></template>
    {{ t('core.home.satelliteEffectsPaused') }}
  </a-button>
</template>

<style scoped>
.effects-paused-chip {
  position: absolute;
  /* 右上角是开发者打榜按钮（SatelliteEggStage 的 .egg-launcher），挪到左上角避开 */
  top: 12px;
  left: 12px;
  z-index: 6;
}
</style>
