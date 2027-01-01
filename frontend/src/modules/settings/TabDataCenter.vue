<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { CloudOutlined, FolderOpenOutlined } from '@ant-design/icons-vue'
import type { ShareFileItem } from '@/api'
import { formatDataCenterTime } from '@/core/i18n/dateDisplay'
import DataCenterAccount from '@/plugin-panel/blocks/DataCenterAccount.vue'
import SectionCard from '@/shared/ui/SectionCard.vue'
import AppModal from '@/shared/ui/AppModal.vue'
import { useSharedFiles } from '@/core/config/useSharedFiles'
import { useShareApi } from '@/core/config/useShareApi'

const { t } = useI18n()
const category = ref<string>()
const { updateMyFileDescription: saveDescription } = useShareApi()
const search = ref('')
const keyword = ref('')
const page = ref(1)
const history = ref<ShareFileItem | null>(null)
const editing = ref<ShareFileItem | null>(null)
const description = ref('')
const saving = ref(false)
const { files, versions, username, categories, refresh } = useSharedFiles(
  page,
  keyword,
  category,
  computed(() => history.value?.fileId ?? null)
)
const { data, error, isFetching } = files
const { data: records, error: historyError, isFetching: loadingHistory } = versions

const categoryOptions = computed(() =>
  Object.entries(categories.value ?? {}).map(([value, label]) => ({ value, label }))
)
watch(category, () => {
  page.value = 1
})
watch(username, () => {
  category.value = undefined
  history.value = editing.value = null
  description.value = search.value = keyword.value = ''
  page.value = 1
})

function find() {
  const next = search.value.trim()
  if (keyword.value === next && page.value === 1) void files.refetch()
  keyword.value = next
  page.value = 1
}

function edit(item: ShareFileItem) {
  editing.value = item
  description.value = item.description || ''
}

async function save() {
  const item = editing.value
  if (!item || saving.value) return
  saving.value = true
  try {
    const result = await saveDescription(item.fileId, description.value)
    if (item !== editing.value) return
    if (!result.ok) {
      if (result.code === 401) void refresh()
      message.error(result.message)
      return
    }
    editing.value = null
    message.success(t('core.themeStore.mine.descriptionSaved'))
    await files.refetch()
  } finally {
    saving.value = false
  }
}

function review(status?: string | null) {
  switch (status) {
    case 'approved':
      return t('core.dataCenter.approved')
    case 'pending':
      return t('core.dataCenter.pending')
    case 'rejected':
      return t('core.dataCenter.rejected')
    default:
      return status || ''
  }
}
</script>

<template>
  <div class="tab-content data-center">
    <SectionCard
      :title="t('core.dataCenter.title')"
      :subtitle="t('core.dataCenter.hint')"
      :icon="CloudOutlined"
    >
      <DataCenterAccount manage />
    </SectionCard>
    <SectionCard :title="t('core.dataCenter.mine')" :icon="FolderOpenOutlined">
      <template v-if="username && data" #actions>
        <span class="secondary">{{ t('core.dataCenter.total', { count: data.total }) }}</span>
      </template>
      <p v-if="!username" class="secondary">{{ t('core.themeStore.mine.loginRequired') }}</p>
      <template v-else>
        <div class="tools">
          <a-select
            v-if="categoryOptions.length"
            v-model:value="category"
            class="category"
            :options="categoryOptions"
            :placeholder="t('core.themeStore.category')"
            allow-clear
          />
          <a-input-search
            v-model:value="search"
            allow-clear
            :placeholder="t('core.dataCenter.search')"
            @search="find"
          />
          <a-button :loading="isFetching" @click="files.refetch()">{{
            t('core.dataCenter.refresh')
          }}</a-button>
        </div>
        <a-alert v-if="error" type="error" :message="error.message" />
        <a-spin v-else :spinning="isFetching">
          <a-empty
            v-if="!isFetching && !data?.items?.length"
            :description="t('core.dataCenter.empty')"
          />
          <div v-for="item in data?.items" :key="item.fileId" class="resource">
            <div class="details">
              <strong>{{ item.displayName || item.fileKey }}</strong>
              <p class="secondary">
                <a-tag v-if="item.categoryKey">{{
                  categories?.[item.categoryKey] || item.categoryKey
                }}</a-tag>
                <span v-if="item.publishedVersionNo">{{
                  t('core.themeStore.mine.published', { version: item.publishedVersionNo })
                }}</span>
                <span
                  v-if="item.latestVersionNo && item.publishedVersionNo !== item.latestVersionNo"
                >
                  v{{ item.latestVersionNo }} {{ review(item.latestReviewStatus) }}
                </span>
                <span v-if="item.status === 'archived'">{{
                  t('core.themeStore.mine.archived')
                }}</span>
                <span v-if="item.status === 'disabled'">{{
                  t('core.themeStore.mine.disabled')
                }}</span>
              </p>
            </div>
            <a-space wrap>
              <a-button type="link" size="small" @click="edit(item)">{{
                t('core.themeStore.mine.editDescription')
              }}</a-button>
              <a-button type="link" size="small" @click="history = item">{{
                t('core.dataCenter.history')
              }}</a-button>
            </a-space>
          </div>
        </a-spin>
        <a-pagination
          v-if="data?.total"
          v-model:current="page"
          :page-size="10"
          :total="data.total"
          size="small"
          hide-on-single-page
          :show-size-changer="false"
        />
      </template>
    </SectionCard>
    <AppModal
      :open="!!history"
      footer="none"
      :title="t('core.dataCenter.history')"
      @cancel="history = null"
    >
      <strong>{{ history?.displayName }}</strong>
      <a-alert v-if="historyError" type="error" :message="historyError.message" />
      <a-spin v-else :spinning="loadingHistory">
        <a-empty v-if="!loadingHistory && !records?.length" />
        <div v-for="record in records" :key="record.versionNo" class="record">
          <strong>v{{ record.versionNo }}</strong>
          <a-tag>{{ review(record.reviewStatus) }}</a-tag>
          <span v-if="record.createdAt" class="secondary">{{
            formatDataCenterTime(record.createdAt)
          }}</span>
          <p v-if="record.changeNote">{{ record.changeNote }}</p>
          <a-alert v-if="record.reviewComment" type="info" :message="record.reviewComment" />
        </div>
      </a-spin>
    </AppModal>
    <AppModal
      :open="!!editing"
      :title="t('core.themeStore.mine.editDescription')"
      :submitting="saving"
      @cancel="editing = null"
      @ok="save"
    >
      <a-form layout="vertical"
        ><a-form-item :label="editing?.displayName">
          <a-textarea
            v-model:value="description"
            :maxlength="2000"
            :rows="5"
            show-count
          /> </a-form-item
      ></a-form>
    </AppModal>
  </div>
</template>

<style scoped>
.tools,
.resource {
  display: flex;
  align-items: center;
  gap: 12px;
}
.tools {
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.tools :deep(.ant-input-search) {
  flex: 1 1 180px;
}
.category {
  min-width: 130px;
  max-width: 100%;
}
.resource,
.record {
  padding-block: 14px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
  overflow-wrap: anywhere;
}
.resource {
  flex-wrap: wrap;
}
.details {
  flex: 1 1 200px;
  min-width: 0;
}
.secondary {
  color: var(--ant-color-text-secondary);
  margin: 4px 0 0;
}
.secondary span + span,
.record strong {
  margin-inline-end: 8px;
}
.secondary span + span {
  margin-inline-start: 8px;
}
.record p {
  white-space: pre-wrap;
  margin: 6px 0;
}
</style>
