<template>
  <SectionCard
    variant="plain"
    :title="hideSectionHeader ? undefined : t('core.comp.extraScripts')"
    :class="{ 'extra-script-section--bare': hideSectionHeader }"
  >
    <a-form-item name="scriptBeforeTask">
      <template #label>
        <FieldLabelWithHint
          variant="form"
          :text="
            t(scope === 'queue' ? 'core.queue.runScriptBefore' : 'core.comp.runScriptBeforeTask')
          "
          :hint="
            t(
              scope === 'queue'
                ? 'core.queue.runCustomScriptBefore'
                : 'core.comp.runCustomScriptBefore'
            )
          "
        />
      </template>
      <a-row :gutter="scope === 'queue' ? [24, 12] : 24" align="middle">
        <a-col :xs="scope === 'queue' ? 24 : 4" :sm="scope === 'queue' ? 6 : 4" :lg="4">
          <SettingToggleButton
            v-if="scope === 'queue'"
            v-model="formData.Info.IfScriptBeforeTask"
            :disabled="loading"
            @change="value => emitSave('Info.IfScriptBeforeTask', value)"
          />
          <a-switch
            v-else
            v-model:checked="formData.Info.IfScriptBeforeTask"
            :disabled="loading"
            size="default"
            @change="emitSave('Info.IfScriptBeforeTask', formData.Info.IfScriptBeforeTask)"
          />
        </a-col>
        <a-col :xs="scope === 'queue' ? 24 : 20" :sm="scope === 'queue' ? 18 : 20" :lg="20">
          <PathPickerField
            v-model="formData.Info.ScriptBeforeTask"
            mode="file"
            :placeholder="t('core.comp.pickScriptFile')"
            :pick-label="t('core.comp.pickFile')"
            :disabled="loading || !formData.Info.IfScriptBeforeTask"
            @pick="selectScriptBeforeTask"
          />
        </a-col>
      </a-row>
    </a-form-item>
    <a-form-item name="scriptAfterTask">
      <template #label>
        <FieldLabelWithHint
          variant="form"
          :text="
            t(scope === 'queue' ? 'core.queue.runScriptAfter' : 'core.comp.runScriptAfterTask')
          "
          :hint="
            t(
              scope === 'queue'
                ? 'core.queue.runCustomScriptAfter'
                : 'core.comp.runCustomScriptAfter'
            )
          "
        />
      </template>
      <a-row :gutter="scope === 'queue' ? [24, 12] : 24" align="middle">
        <a-col :xs="scope === 'queue' ? 24 : 4" :sm="scope === 'queue' ? 6 : 4" :lg="4">
          <SettingToggleButton
            v-if="scope === 'queue'"
            v-model="formData.Info.IfScriptAfterTask"
            :disabled="loading"
            @change="value => emitSave('Info.IfScriptAfterTask', value)"
          />
          <a-switch
            v-else
            v-model:checked="formData.Info.IfScriptAfterTask"
            :disabled="loading"
            size="default"
            @change="emitSave('Info.IfScriptAfterTask', formData.Info.IfScriptAfterTask)"
          />
        </a-col>
        <a-col :xs="scope === 'queue' ? 24 : 20" :sm="scope === 'queue' ? 18 : 20" :lg="20">
          <PathPickerField
            v-model="formData.Info.ScriptAfterTask"
            mode="file"
            :placeholder="t('core.comp.pickScriptFile')"
            :pick-label="t('core.comp.pickFile')"
            :disabled="loading || !formData.Info.IfScriptAfterTask"
            @pick="selectScriptAfterTask"
          />
        </a-col>
      </a-row>
    </a-form-item>
  </SectionCard>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import FieldLabelWithHint from '@/components/ui/FieldLabelWithHint.vue'
import PathPickerField from '@/components/ui/PathPickerField.vue'
import SettingToggleButton from '@/components/SettingToggleButton.vue'
import { SectionCard } from '@/components/ui'

const { t } = useI18n()

const logger = window.electronAPI.getLogger('额外脚本配置')

const formData = defineModel<any>('formData', { required: true })
const props = defineProps<{
  loading: boolean
  scope?: 'task' | 'queue'
  // 卡片化页面（如 MaaEnd 用户编辑页）由外层卡片提供标题时隐藏内部标题
  hideSectionHeader?: boolean
}>()

const emit = defineEmits<{
  save: [key: string, value: any]
}>()

const emitSave = (key: string, value: any) => {
  emit('save', key, value)
}

const selectScriptBeforeTask = async () => {
  try {
    const path = await window.electronAPI?.selectFile([
      { name: t('core.comp.executables'), extensions: ['exe', 'bat', 'cmd', 'ps1'] },
      { name: t('core.comp.scriptFiles'), extensions: ['py', 'js', 'sh'] },
      { name: t('core.comp.allFiles'), extensions: ['*'] },
    ])

    if (path && path.length > 0) {
      formData.value.Info.ScriptBeforeTask = path[0]
      message.success(
        t(props.scope === 'queue' ? 'core.queue.preTaskScriptPath' : 'core.comp.preTaskScriptPath')
      )
      emitSave('Info.ScriptBeforeTask', path[0])
    }
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`选择任务前脚本失败: ${errorMsg}`)
    message.error(t('core.comp.couldNotPickFile'))
  }
}

const selectScriptAfterTask = async () => {
  try {
    const path = await window.electronAPI?.selectFile([
      { name: t('core.comp.executables'), extensions: ['exe', 'bat', 'cmd', 'ps1'] },
      { name: t('core.comp.scriptFiles'), extensions: ['py', 'js', 'sh'] },
      { name: t('core.comp.allFiles'), extensions: ['*'] },
    ])

    if (path && path.length > 0) {
      formData.value.Info.ScriptAfterTask = path[0]
      message.success(
        t(
          props.scope === 'queue' ? 'core.queue.postTaskScriptPath' : 'core.comp.postTaskScriptPath'
        )
      )
      emitSave('Info.ScriptAfterTask', path[0])
    }
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`选择任务后脚本失败: ${errorMsg}`)
    message.error(t('core.comp.couldNotPickFile'))
  }
}
</script>

<style scoped>
.extra-script-section--bare {
  margin-bottom: 0;
}
</style>
