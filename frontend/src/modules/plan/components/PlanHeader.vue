<template>
  <PageHeader :title="t('core.plan.title')">
    <template #meta>
      <DocLink :url="MAS_DOC_URLS.plans" />
    </template>
    <template #actions>
      <a-space class="header-actions" size="middle">
        <a-dropdown :trigger="['click']">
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
  <UniversalPlanCreateDialog
    ref="universalDialog"
    :active-plan-id="activePlanId"
    :creating="creating"
    @create="addPlan(PLAN_CONFIG_TYPES.UNIVERSAL, { scriptId: $event })"
  />
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useScriptCapabilities } from '@/platform/plugins/useScriptCapabilities'
import UniversalPlanCreateDialog from './UniversalPlanCreateDialog.vue'
import { useI18n } from 'vue-i18n'
import { DeleteOutlined, DownOutlined } from '@ant-design/icons-vue'
import { PLAN_CONFIG_TYPES } from '@/platform/plans/planTypes'
import { getAvailablePlanTypes, type PlanTypeOption } from '@/modules/plan/planTypeRegistry'
import type { PlanListItem } from '../planList'
import { ConfirmActionButton, PageHeader } from '@/shared/ui'
import DocLink from '@/platform/ui/DocLink.vue'
import { MAS_DOC_URLS } from '@/platform/runtime/openExternal'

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

const universalDialog = ref<InstanceType<typeof UniversalPlanCreateDialog> | null>(null)
const addPlan = (key: string, owner?: { scriptId: string }) => {
  const plan = availablePlanTypes.value.find(option => option.configType === key)
  if (plan) emit('add-plan', plan, owner)
}
const onAddPlanMenu = ({ key }: { key: string }) => {
  if (key === PLAN_CONFIG_TYPES.UNIVERSAL) {
    void universalDialog.value?.show()
    return
  }
  addPlan(key)
}
</script>
