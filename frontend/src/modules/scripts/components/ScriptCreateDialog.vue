<template>
  <AppModal
    :open="open"
    :width="960"
    :submitting="submitting"
    footer="custom"
    :z-index="900"
    :body-style="{ height: '500px', minHeight: 0, overflowY: 'auto' }"
    class="script-create-dialog"
    :title="t('core.scripts.create.title')"
    @cancel="handleCancel"
  >
    <div class="create-layout">
      <section class="step-content">
        <template v-if="currentStep === 'type'">
          <StepHeading
            :title="t('core.scripts.create.typeHeading')"
            :description="t('core.scripts.create.typeHeadingDesc')"
          />
          <ScriptTypeStep
            v-model="selectedType"
            :options="availableTypes"
            :loading="capabilities.loading.value"
            :error="capabilities.error.value"
            @retry="capabilities.refresh"
          />
        </template>

        <!-- MFW 家族第二步：项目从哪来（新建一个别的项目 / 复用已导入的同类型项目），
             选中状态留在这里 -->
        <template v-else-if="currentStep === 'config' && isMfwFamily(selectedType)">
          <StepHeading :title="t('core.scripts.create.mfwSourceHeading')" />
          <MaaFWSourceStep
            v-model:value="selectedMfwChoice"
            :type="selectedType"
            :choices="mfwReuseChoices"
            :loading="mfwSourcesLoading"
            :error="mfwSourcesError"
            @retry="emit('request-mfw-sources')"
          />
        </template>
      </section>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <a-button :disabled="!canGoBack || submitting" @click="handleBack">
          <template #icon><ArrowLeftOutlined /></template>
          {{ t('core.scripts.create.back') }}
        </a-button>
        <a-space>
          <a-button :disabled="submitting" @click="handleCancel">{{
            t('core.common.cancel')
          }}</a-button>
          <a-button
            type="primary"
            :loading="submitting"
            :disabled="nextDisabled"
            @click="handleNext"
          >
            {{ primaryButtonText }}
          </a-button>
        </a-space>
      </div>
    </template>
  </AppModal>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import ScriptTypeStep from './ScriptTypeStep.vue'
import { isBuiltinScriptType } from '@/core/scripts/scriptMetadata'
import { useScriptCapabilities } from '@/core/plugins/useScriptCapabilities'
import { computed, defineComponent, h, ref, toRef, watch } from 'vue'
import { ArrowLeftOutlined } from '@ant-design/icons-vue'
import type { ProjectSourceItem } from '@/core/plugins/useMaaFWEmbeddedApi'
import AppModal from '@/shared/ui/AppModal.vue'
import MaaFWSourceStep from './MaaFWSourceStep.vue'
import {
  buildCreateRequest,
  buildCreateSteps,
  isMfwFamily,
  getScriptTypeOptions,
  type CreateStepKey,
  type ScriptCreateRequest,
} from './scriptCreateFlow'
import { useMfwCreateSource } from './useMfwCreateSource'

const { t } = useI18n()

const StepHeading = defineComponent({
  props: { title: { type: String, required: true }, description: { type: String, default: '' } },
  setup(props) {
    const text = () => (props.description ? [h('p', props.description)] : [])
    return () => h('div', { class: 'step-heading' }, [h('h3', props.title), ...text()])
  },
})

const props = defineProps<{
  open: boolean
  submitting: boolean
  /** 有健康副本的 MFW 家族脚本：MFW 家族第二步「复用已有脚本的项目」的候选（按类型筛在这里做） */
  mfwSources: ProjectSourceItem[]
  mfwSourcesLoading: boolean
  /** 候选列表没读出来时的原因；有值就显示错误条 + 重试，而不是把它当成「没有可复用的脚本」 */
  mfwSourcesError: string | null
}>()

const emit = defineEmits<{
  'update:open': [open: boolean]
  'request-mfw-sources': []
  submit: [request: ScriptCreateRequest]
}>()

const currentStep = ref<CreateStepKey>('type')
const selectedType = ref('MAA')
const { selectedMfwChoice, mfwReuseChoices, selectedMfwReuse, skipMfwSourceStep, resetMfwSource } =
  useMfwCreateSource({
    selectedType,
    isOpen: () => props.open,
    sources: () => props.mfwSources,
    sourcesLoading: () => props.mfwSourcesLoading,
    sourcesError: () => props.mfwSourcesError,
    requestSources: () => emit('request-mfw-sources'),
  })
const steps = computed(() => buildCreateSteps({ type: selectedType.value }))
const currentStepIndex = computed(() =>
  Math.max(
    0,
    steps.value.findIndex(step => step.key === currentStep.value)
  )
)
const canGoBack = computed(() => currentStepIndex.value > 0)
const capabilities = useScriptCapabilities(toRef(props, 'open'))
const availableTypes = computed(() =>
  getScriptTypeOptions(capabilities.types.value, capabilities.provided.value, t)
)
watch(capabilities.error, error => {
  // 能力读取失败时返回带重试入口的步骤，避免配置步骤只剩不可用的下一步按钮。
  if (error && props.open) currentStep.value = 'type'
})
watch(availableTypes, options => {
  // 原类型被停用时退回类型选择，清除该类型的复用选择。
  if (!options.some(option => option.value === selectedType.value)) {
    selectedType.value = options[0]?.value ?? ''
    currentStep.value = 'type'
    selectedMfwChoice.value = 'new'
  }
})
const isMfwStep = computed(() => currentStep.value === 'config' && isMfwFamily(selectedType.value))
const nextDisabled = computed(() => {
  if (
    props.submitting ||
    capabilities.loading.value ||
    capabilities.error.value ||
    !availableTypes.value.some(option => option.value === selectedType.value)
  )
    return true
  if (isMfwStep.value) {
    return selectedMfwChoice.value !== 'new' && (props.mfwSourcesLoading || !selectedMfwReuse.value)
  }
  return false
})
const primaryButtonText = computed(() => {
  if (currentStep.value === 'type') {
    if (!isBuiltinScriptType(selectedType.value)) return t('core.scripts.create.title')
    return steps.value.length > 1 && !skipMfwSourceStep.value
      ? t('core.scripts.create.next')
      : t('core.scripts.create.createAndConfigure')
  }
  if (isMfwStep.value) {
    return selectedMfwChoice.value !== 'new'
      ? t('core.scripts.create.createAndReuse')
      : t('core.scripts.create.createAndConfigure')
  }
  return t('core.scripts.create.next')
})

watch(
  () => props.open,
  open => {
    if (open) resetDialog()
  }
)

const resetDialog = () => {
  currentStep.value = 'type'
  selectedType.value = availableTypes.value.some(option => option.value === 'MAA')
    ? 'MAA'
    : (availableTypes.value[0]?.value ?? 'MAA')
  resetMfwSource()
}

const handleBack = () => {
  if (props.submitting) return
  const previousStep = steps.value[currentStepIndex.value - 1]
  if (previousStep) currentStep.value = previousStep.key
}

const handleNext = () => {
  // 列表刷新或类型不可用时不继续创建流程。
  if (nextDisabled.value) return
  if (currentStep.value === 'type') {
    if (steps.value.length > 1 && !skipMfwSourceStep.value) {
      currentStep.value = 'config'
      if (isMfwFamily(selectedType.value)) {
        emit('request-mfw-sources')
      }
    } else {
      submitCurrentSelection()
    }
    return
  }
  if (isMfwStep.value) submitCurrentSelection()
}

const submitCurrentSelection = () => {
  const request = buildCreateRequest({
    type: selectedType.value,
    mfwSourceMode: selectedMfwChoice.value === 'new' ? 'new' : 'reuse',
    mfwSourceScriptId: selectedMfwReuse.value?.scriptId ?? null,
  })
  if (request) emit('submit', request)
}

const handleCancel = () => emit('update:open', false)
</script>

<style scoped>
:global(.script-create-dialog) {
  top: 64px;
  padding-bottom: 16px;
}

:global(.script-create-dialog .ant-modal-content) {
  display: flex;
  flex-direction: column;
  max-height: calc(100vh - 128px);
  overflow: hidden;
}

.step-content {
  min-width: 0;
  padding: 16px 4px;
  background: var(--ant-color-bg-elevated);
}

:deep(.step-heading h3) {
  margin: 0;
  color: var(--ant-color-text);
  font-size: 18px;
}

:deep(.step-heading p) {
  margin: 6px 0 20px;
  color: var(--ant-color-text-secondary);
}

.dialog-footer {
  display: flex;
  justify-content: space-between;
}
</style>
