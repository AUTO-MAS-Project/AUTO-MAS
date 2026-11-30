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
  candidateDirs,
  detectWithPlugin,
  findMfwProject,
  importIntoMfw,
  isMfwAvailable,
  markChecked,
  shouldCheckOnOpen,
  type MfwProjectHint,
} from '../composables/useMfwProjectHint'

/**
 * 通用脚本的目录是 MaaFramework 项目时提示转 MFW（自带检测与转换，编辑页只需挂上它）。
 * 页面就绪（ready）时按「每个脚本只查一次」查；之后根目录或主程序路径一变就再查。
 */
const props = defineProps<{
  scriptId: string
  scriptName: string
  rootPath?: string | null
  scriptPath?: string | null
  ready: boolean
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

// 检测是异步的：路径变了以后，旧路径的结果不能再弹出来，转换和删除前也要核一遍
let seq = 0
const sameDir = (a: string, b: string) =>
  a.replace(/\//g, '\\').toLowerCase() === b.replace(/\//g, '\\').toLowerCase()
const stillCandidate = (dir: string) =>
  candidateDirs(props.rootPath, props.scriptPath).some(candidate => sameDir(candidate, dir))

const check = async (trigger: 'open' | 'pick') => {
  const mine = ++seq
  try {
    const dirs = candidateDirs(props.rootPath, props.scriptPath)
    const mfwAvailable = await isMfwAvailable()
    if (trigger === 'open' && !shouldCheckOnOpen(props.scriptId, mfwAvailable)) return
    // 没有路径时不算查过；选路径时查过的，下次打开页面也不再查
    if (!dirs.length || !window.electronAPI?.fileExists) return
    markChecked(props.scriptId, mfwAvailable)
    const found = await findMfwProject(dirs, mfwAvailable, {
      fileExists: path => window.electronAPI.fileExists(path),
      detect: detectWithPlugin,
      log: text => logger.info(text),
    })
    if (found && mine === seq && stillCandidate(found.projectPath)) {
      logger.info(`通用脚本目录是 MaaFramework 项目，提示转 MFW: ${found.projectPath}`)
      hint.value = found
    }
  } catch (error) {
    logger.warn(`检查 MaaFramework 项目失败: ${error instanceof Error ? error.message : error}`)
  }
}

let timer: ReturnType<typeof setTimeout> | undefined
watch(
  () => props.ready,
  ready => ready && void check('open'),
  { immediate: true }
)
watch(
  () => [props.rootPath, props.scriptPath],
  () => {
    if (!props.ready) return
    seq++
    if (!converting.value) hint.value = null
    clearTimeout(timer)
    timer = setTimeout(() => void check('pick'), 500)
  }
)
onBeforeUnmount(() => clearTimeout(timer))

const convert = async () => {
  const current = hint.value
  if (!current || converting.value) return
  if (!stillCandidate(current.projectPath)) {
    hint.value = null
    return
  }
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
    if (removeOriginal) {
      // 转换期间路径被改成别的目录了，原脚本已不是这个项目，不删
      if (!stillCandidate(current.projectPath)) {
        logger.warn(`转换期间原通用脚本路径已变，不删除: ${props.scriptId}`)
      } else if (!(await deleteScript(props.scriptId))) {
        logger.warn(`转为 MFW 后删除原通用脚本失败: ${props.scriptId}`)
      }
    }
    logger.info(`通用脚本 ${props.scriptId} 已转为 MFW 脚本 ${created.scriptId}`)
    message.success(t('core.edit.mfwHintConverted'))
    hint.value = null
    openEditor('MaaFW', 'setup', { id: created.scriptId })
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
