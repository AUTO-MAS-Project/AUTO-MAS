<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { DeleteOutlined, EllipsisOutlined, FileZipOutlined } from '@ant-design/icons-vue'
import UnavailableConfigCards from '@/components/UnavailableConfigCards.vue'
import { useSpecialtyIssueReport } from '@/composables/useSpecialtyIssueReport'
import type { UnavailableScriptCard } from '../scriptListModel'
import { useScriptApi } from '@/composables/useScriptApi'

/** 托管页里所属插件不可用的托管：只读卡片，删除成功后从列表移除。 */
const items = defineModel<UnavailableScriptCard[]>('items', { required: true })

const { t } = useI18n()
const { exportingScriptId, exportSpecialtyIssueReport, reportLabel } = useSpecialtyIssueReport(
  window.electronAPI.getLogger('专项问题包'),
  computed(() => items.value.some(item => item.scriptConfigType === 'MaaEndConfig'))
)
const { deleteScript } = useScriptApi()
const deletingId = ref<string | null>(null)

const handleDelete = async (scriptId: string) => {
  deletingId.value = scriptId
  try {
    if (await deleteScript(scriptId))
      items.value = items.value.filter(item => item.uid !== scriptId)
  } finally {
    deletingId.value = null
  }
}
</script>

<template>
  <UnavailableConfigCards
    :items="items"
    kind="script"
    :deleting-id="deletingId"
    @delete="handleDelete"
  >
    <template #actions="{ item, confirmDelete }">
      <a-dropdown v-if="reportLabel(item)" :trigger="['click']">
        <a-button :loading="deletingId === item.uid || exportingScriptId === item.uid">
          <template #icon><EllipsisOutlined /></template>
          {{ t('core.comp.more') }}
        </a-button>
        <template #overlay>
          <a-menu>
            <a-menu-item
              key="export-issue-report"
              :disabled="Boolean(exportingScriptId)"
              @click="exportSpecialtyIssueReport(item.uid, item)"
            >
              <FileZipOutlined />
              {{ t('core.comp.exportSpecialtyIssueReport', { label: reportLabel(item) }) }}
            </a-menu-item>
            <a-menu-divider />
            <a-menu-item key="delete" danger @click="confirmDelete">
              <DeleteOutlined />
              {{ t('core.comp.deleteScript') }}
            </a-menu-item>
          </a-menu>
        </template>
      </a-dropdown>
      <a-button v-else danger :loading="deletingId === item.uid" @click="confirmDelete">
        <template #icon><DeleteOutlined /></template>
        {{ t('core.unavailableConfig.delete') }}
      </a-button>
    </template>
  </UnavailableConfigCards>
</template>
