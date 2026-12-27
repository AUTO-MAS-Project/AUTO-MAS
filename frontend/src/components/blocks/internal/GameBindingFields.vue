<template>
  <template v-if="routeVisible && (bindingSupported || hasBinding || loading)">
    <SectionCard
      :variant="variant === 'section' ? 'plain' : 'card'"
      :title="bindingText('game.label', 'core.games.defaultBinding')"
      :icon="variant === 'card' ? DesktopOutlined : undefined"
      class="game-binding-card"
      :class="variant === 'section' ? 'game-binding-section' : 'game-binding-standalone'"
    >
      <template #actions>
        <router-link to="/games" class="manage-link">
          {{ t('core.games.manageTargets') }} →
        </router-link>
      </template>
      <a-alert v-if="error" type="error" :message="error.message" show-icon class="binding-alert">
        <template #action>
          <a-button size="small" @click="reload">{{ t('core.games.retry') }}</a-button>
        </template>
      </a-alert>
      <a-alert
        v-if="bindingWarning"
        type="warning"
        :message="bindingWarning"
        show-icon
        class="binding-alert"
      >
        <template v-if="bindingProblem" #action>
          <a-button size="small" :disabled="controlsDisabled" @click="resetBinding">
            {{ t('core.edit.clear') }}
          </a-button>
        </template>
      </a-alert>
      <a-form layout="vertical" size="large" :disabled="controlsDisabled">
        <div class="config-field-grid">
          <div class="config-field-grid-item" style="--config-field-span: 8">
            <a-form-item
              :label="bindingText('game.game_id.label', 'core.games.target')"
              class="binding-form-item"
            >
              <a-select
                label-in-value
                :value="targetValue"
                :loading="loading"
                :disabled="controlsDisabled"
                show-search
                option-filter-prop="label"
                @change="changeTarget"
              >
                <a-select-option value="-">{{ t('core.games.noTarget') }}</a-select-option>
                <a-select-option
                  v-for="option in targetOptions"
                  :key="option.value"
                  :value="option.value"
                  :label="option.label"
                  :disabled="!!option.disabledReason"
                  :title="option.disabledReason ?? option.warning ?? undefined"
                >
                  {{ option.label
                  }}<span v-if="option.disabledReason"> — {{ option.disabledReason }}</span
                  ><span v-else-if="option.warning" class="option-warning">
                    — {{ option.warning }}</span
                  >
                </a-select-option>
              </a-select>
            </a-form-item>
          </div>
          <div
            v-if="binding.game_id !== '@parent'"
            class="config-field-grid-item"
            style="--config-field-span: 8"
          >
            <a-form-item
              :label="bindingText('game.device_id.label', 'core.games.device')"
              class="binding-form-item"
            >
              <a-select
                :value="binding.device_id"
                :disabled="
                  controlsDisabled ||
                  excludedTarget ||
                  draft?.deviceDisabled ||
                  !bindingSupported ||
                  binding.game_id === '-'
                "
                @change="selectDevice"
              >
                <a-select-option value="-">{{
                  bindingText('game.device_id.placeholder', 'core.games.selectDevice')
                }}</a-select-option>
                <a-select-option
                  v-for="device in deviceOptions"
                  :key="device.value"
                  :value="device.value"
                  :disabled="device.disabled"
                >
                  {{ device.label }}
                </a-select-option>
              </a-select>
            </a-form-item>
          </div>
        </div>
      </a-form>
    </SectionCard>
  </template>
</template>

<script setup lang="ts">
import { computed, inject } from 'vue'
import '@/components/declarative/declarativeTypography.css'
import '@/components/declarative/declarativeGrid.css'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { DesktopOutlined } from '@ant-design/icons-vue'
import { SectionCard } from '@/components/ui'
import { gameBindingDraftKey, useGameBinding } from '@/composables/useGameBinding'
import { createDeclarativeI18n } from '@/components/declarative/declarativeI18n'

const props = withDefaults(
  defineProps<{
    scriptId: string
    variant?: 'card' | 'section'
    namespace?: string
    immediate?: boolean
  }>(),
  { variant: 'card' }
)

const { t, te, locale } = useI18n()
const route = useRoute()
const userId = computed(() =>
  typeof route.params.userId === 'string' ? route.params.userId : undefined
)
const i18n = computed(() =>
  createDeclarativeI18n(
    t,
    te,
    locale.value,
    props.namespace ?? '',
    userId.value ? 'user' : 'script'
  )
)
const bindingText = (path: string, fallback: string) => i18n.value.config(path) ?? t(fallback)
const routeVisible = computed(
  () => route.meta.scriptPage !== 'userAdd' && !route.path.includes('/users/add/')
)
const draft = props.immediate ? undefined : inject(gameBindingDraftKey, undefined)
const {
  binding,
  loading,
  targetOptions,
  selected,
  bindingSupported,
  hasBinding,
  bindingProblem,
  bindingWarning,
  deviceOptions,
  controlsDisabled,
  error,
  resetBinding,
  selectTarget,
  selectDevice,
  reload,
} = useGameBinding({ scriptId: () => props.scriptId, userId, enabled: routeVisible, draft })

// 旧独立绑定只回显名称，不把已排除的目标加回候选。
const excludedTarget = computed(
  () =>
    !!userId.value &&
    binding.value.game_id !== '-' &&
    binding.value.game_id !== '@parent' &&
    !targetOptions.value.some(option => option.value === binding.value.game_id)
)
const targetValue = computed(() => ({
  value: binding.value.game_id,
  label: excludedTarget.value
    ? selected.value?.document.info?.name || t('core.games.bindingUnsupported')
    : undefined,
}))

function changeTarget(option: unknown) {
  if (option && typeof option === 'object' && 'value' in option) return selectTarget(option.value)
}
</script>

<style scoped>
.game-binding-standalone {
  margin-bottom: 16px;
}

.binding-alert {
  margin-bottom: 12px;
}

.manage-link {
  font-size: 13px;
  color: var(--ant-color-link);
}

.binding-form-item {
  margin-bottom: 0;
}

.game-binding-card :deep(.ant-form-item-label) {
  padding-bottom: 8px;
}

.game-binding-card :deep(.ant-form-item-label > label) {
  height: auto;
  font-size: var(--config-field-label-size);
  font-weight: 600;
  line-height: var(--config-field-label-line-height);
}

.option-warning {
  color: var(--ant-color-warning);
}
</style>
