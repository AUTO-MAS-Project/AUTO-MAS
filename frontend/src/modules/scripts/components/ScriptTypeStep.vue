<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { SearchOutlined } from '@ant-design/icons-vue'
import SelectableOptionCard from '@/core/ui/SelectableOptionCard.vue'
import SelectableOptionList from '@/core/ui/SelectableOptionList.vue'
import NoData from '@/shared/ui/NoData.vue'
import ApiRetryAlert from '@/shared/ui/ApiRetryAlert.vue'
import { filterScriptTypeOptions, type ScriptTypeOption } from './scriptCreateFlow'

const props = defineProps<{ options: ScriptTypeOption[]; loading: boolean; error: string | null }>()
const selectedType = defineModel<string>({ required: true })
const emit = defineEmits<{ retry: [] }>()
const { t } = useI18n()
const typeKeyword = ref('')
const filteredTypes = computed(() => filterScriptTypeOptions(props.options, typeKeyword.value))
const clearTypeFilters = () => {
  // 清空类型搜索，重新展示全部可创建类型。
  typeKeyword.value = ''
}
</script>

<template>
  <ApiRetryAlert :error="error" :loading="loading" @retry="emit('retry')" />
  <a-spin :spinning="loading">
    <div v-if="!error">
      <div class="list-toolbar single">
        <a-input
          v-model:value="typeKeyword"
          allow-clear
          :placeholder="t('core.scripts.create.typeSearch')"
        >
          <template #prefix><SearchOutlined /></template>
        </a-input>
      </div>
      <SelectableOptionList v-if="filteredTypes.length" v-model="selectedType">
        <div class="type-grid">
          <SelectableOptionCard
            v-for="option in filteredTypes"
            :key="option.value"
            :value="option.value"
            :title="option.title"
            :description="option.description"
            :selected="selectedType === option.value"
            radio-position="end"
          >
            <template #icon>
              <img :src="option.icon" :alt="option.title" class="selectable-option-image" />
            </template>
          </SelectableOptionCard>
        </div>
      </SelectableOptionList>
      <NoData v-else-if="!loading" :description="t('core.scripts.create.noTypeMatch')">
        <a-button @click="clearTypeFilters">{{ t('core.scripts.clearSearch') }}</a-button>
      </NoData>
    </div>
  </a-spin>
</template>

<style scoped>
.list-toolbar {
  margin-bottom: 16px;
}
.type-grid {
  display: grid;
  width: 100%;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

@media (max-width: 760px) {
  .type-grid {
    grid-template-columns: 1fr;
  }
}
</style>
