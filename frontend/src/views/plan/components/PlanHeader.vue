<template>
  <PageHeader :title="t('core.plan.title')">
    <template #meta>
      <DocLink :url="MAS_DOC_URLS.plans" />
    </template>
    <template #actions>
      <a-space class="header-actions" size="middle">
        <a-dropdown v-if="availablePlanTypes.length" :trigger="['click']">
          <template #overlay>
            <a-menu @click="onAddPlanMenu">
              <a-menu-item v-for="planType in availablePlanTypes" :key="planType.configType">
                {{ t('core.plan.createTyped', { name: planType.displayName }) }}
              </a-menu-item>
            </a-menu>
          </template>
          <a-button type="primary" size="large">
            {{ t('core.plan.create') }}
            <DownOutlined />
          </a-button>
        </a-dropdown>

        <ConfirmActionButton
          v-if="planList.length > 0"
          risk="low"
          tone="danger"
          size="large"
          :title="t('core.plan.deleteConfirm')"
          :disabled="!activePlanId || creating"
          :confirm="() => removePlan(activePlanId)"
        >
          <template #icon>
            <DeleteOutlined />
          </template>
          {{ t('core.plan.deleteCurrent') }}
        </ConfirmActionButton>
      </a-space>
    </template>
  </PageHeader>
  <ScriptPlanCreateDialog
    ref="scriptDialog"
    :active-plan-id="activePlanId"
    :creating="creating"
    @create="addPlan(pendingType, { scriptId: $event })"
  />
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useScriptCapabilities } from '@/composables/useScriptCapabilities'
import ScriptPlanCreateDialog from './ScriptPlanCreateDialog.vue'
import { useI18n } from 'vue-i18n'
import { DeleteOutlined, DownOutlined } from '@ant-design/icons-vue'
import { getAvailablePlanTypes, type PlanTypeOption } from '@/utils/planTypeRegistry'
import type { PlanListItem } from '../planList'
import { ConfirmActionButton, PageHeader } from '@/components/ui'
import DocLink from '@/components/DocLink.vue'
import { MAS_DOC_URLS } from '@/utils/openExternal'

const { t } = useI18n()
const capabilities = useScriptCapabilities(ref(true))
const availablePlanTypes = computed(() =>
  getAvailablePlanTypes(capabilities.types.value, capabilities.provided.value)
)

interface Props {
  planList: PlanListItem[]
  activePlanId: string
  creating?: boolean
  removePlan: (planId: string) => void | Promise<unknown>
}

defineProps<Props>()
const emit = defineEmits<{
  'add-plan': [plan: PlanTypeOption, owner?: { scriptId: string }]
}>()

const pendingType = ref('')
const scriptDialog = ref<InstanceType<typeof ScriptPlanCreateDialog> | null>(null)
const addPlan = (key: string, owner?: { scriptId: string }) => {
  const plan = availablePlanTypes.value.find(option => option.configType === key)
  if (plan) emit('add-plan', plan, owner)
}
const onAddPlanMenu = ({ key }: { key: string }) => {
  const plan = availablePlanTypes.value.find(option => option.configType === key)
  if (plan?.ownerType) {
    pendingType.value = key
    void scriptDialog.value?.show(plan.ownerType)
    return
  }
  addPlan(key)
}
</script>
