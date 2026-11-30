<template>
  <a-modal
    :open="!!hint"
    :title="t('core.edit.mfwHintTitle')"
    :mask-closable="!converting"
    :closable="!converting"
    :keyboard="!converting"
    @cancel="converting || (hint = null)"
  >
    <template v-if="hint">
      <p>{{ body }}</p>
      <a class="mfw-hint-doc" :href="docUrl" @click.prevent="openDoc">
        {{ t('core.edit.mfwHintDocLink') }}
        <ExportOutlined />
      </a>
      <div v-if="hint.canConvert" class="mfw-hint-delete">
        <a-checkbox v-model:checked="deleteOriginal" :disabled="converting">
          {{ t('core.edit.mfwHintDeleteOriginal') }}
        </a-checkbox>
        <a-alert
          v-if="deleteOriginal"
          class="mfw-hint-delete-warning"
          type="warning"
          show-icon
          :message="t('core.edit.mfwHintDeleteWarning')"
        />
      </div>
    </template>
    <template #footer>
      <template v-if="hint?.canConvert">
        <a-button :disabled="converting" @click="hint = null">
          {{ t('core.edit.mfwHintKeep') }}
        </a-button>
        <a-button type="primary" :loading="converting" @click="convert">
          {{ t('core.edit.mfwHintConvert') }}
        </a-button>
      </template>
      <a-button v-else type="primary" @click="hint = null">
        {{ t('core.edit.mfwHintGotIt') }}
      </a-button>
    </template>
  </a-modal>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { ExportOutlined } from '@ant-design/icons-vue'
import { useLocale } from '@/composables/useLocale'
import { useScriptApi } from '@/composables/useScriptApi'
import { useScriptEditorNavigation } from '@/router/scriptEditorRoutes'
import { MAS_DOC_URLS, localizeDocUrl, openHelpLink } from '@/utils/openExternal'
import {
  detectWithPlugin,
  findMfwProject,
  importIntoMfw,
  isMfwAvailable,
  rootDir,
  type MfwProjectHint,
} from '../composables/useMfwProjectHint'

/**
 * 通用脚本选的根目录是 MaaFramework 项目时提示转 MFW（自带检测与转换，编辑页只需挂上它）。
 * 新建的脚本第一次设置根目录时，编辑页调 `detect(路径, 这次的保存)`：检测在后台和保存同时进行，
 * 这一次的检测有结果、且这一次保存成功才弹出。每次选目录编辑页都先调 `cancel()` 作废还没返回的检测。
 * 打开页面不查，已设过根目录的脚本改目录也不查。
 */
const props = defineProps<{
  scriptId: string
  scriptName: string
}>()

const { t } = useI18n()
const { locale } = useLocale()
const logger = window.electronAPI.getLogger('通用脚本编辑')
const openEditor = useScriptEditorNavigation()
const { addScript, deleteScript, updateScript } = useScriptApi()

const hint = ref<MfwProjectHint | null>(null)
const converting = ref(false)
const deleteOriginal = ref(false)
watch(hint, () => (deleteOriginal.value = false))

let latest = 0

const findProject = async (root: string) =>
  findMfwProject([root], await isMfwAvailable(), {
    fileExists: path => window.electronAPI.fileExists(path),
    detect: detectWithPlugin,
    log: text => logger.info(text),
  })

/** 作废还没返回的检测，收起没在转换中的提示 */
const cancel = () => {
  latest++
  if (!converting.value) hint.value = null
}

/** 后台查选中的根目录；saving 是这一次的保存 */
const detect = async (path: string, saving: Promise<boolean>) => {
  cancel()
  const mine = latest
  const root = rootDir(path)
  if (!root || !window.electronAPI?.fileExists) return
  try {
    const [saved, found] = await Promise.all([saving, findProject(root)])
    if (!found || !saved || !alive || mine !== latest) return
    logger.info(`通用脚本目录是 MaaFramework 项目，提示转 MFW: ${found.projectPath}`)
    hint.value = found
  } catch (error) {
    logger.warn(`检查 MaaFramework 项目失败: ${error instanceof Error ? error.message : error}`)
  }
}

// 离开页面后，转换完成也不再跳转、不再弹提示
let alive = true
onBeforeUnmount(() => (alive = false))
defineExpose({ detect, cancel })

const convert = async () => {
  const current = hint.value
  if (!current || converting.value) return
  const removeOriginal = deleteOriginal.value
  converting.value = true
  try {
    const created = await addScript('MaaFW')
    if (!created) return
    try {
      await importIntoMfw(created.scriptId, current.projectPath)
    } catch (error) {
      const reason = error instanceof Error ? error.message : String(error)
      logger.error(`转为 MFW 时导入项目失败: ${reason}`)
      message.error(t('core.edit.mfwHintConvertFailed', { reason }))
      await deleteScript(created.scriptId)
      return
    }
    // 名字沿用这个通用脚本；改不成不影响转换
    if (props.scriptName) {
      await updateScript(created.scriptId, { Info: { Name: props.scriptName } })
    }
    if (removeOriginal && !(await deleteScript(props.scriptId))) {
      logger.warn(`转为 MFW 后删除原通用脚本失败: ${props.scriptId}`)
    }
    logger.info(`通用脚本 ${props.scriptId} 已转为 MFW 脚本 ${created.scriptId}`)
    message.success(t('core.edit.mfwHintConverted'))
    hint.value = null
    if (alive) openEditor('MaaFW', 'setup', { id: created.scriptId })
  } finally {
    converting.value = false
  }
}

const body = computed(() => {
  const current = hint.value
  if (!current?.canConvert) return t('core.edit.mfwHintNoMfwBody')
  if (!current.name) return t('core.edit.mfwHintConvertBody')
  const project = current.version ? `${current.name} ${current.version}` : current.name
  return t('core.edit.mfwHintConvertBodyNamed', { project })
})
const docUrl = computed(() => localizeDocUrl(MAS_DOC_URLS.maafw, locale.value))
const openDoc = () => openHelpLink(docUrl.value, 'docs', 'script')
</script>

<style scoped>
.mfw-hint-doc {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.mfw-hint-delete {
  margin-top: 16px;
}

.mfw-hint-delete-warning {
  margin-top: 8px;
}
</style>
