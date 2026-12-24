import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { scriptFileFilters } from '@/utils/scriptFileFilters'
import { canRunFile, fileType, SCRIPT_FILE_TYPES } from './scriptBinModel'

/** 跑不了的直接说。 */
export function checkScriptFile(
  path: string,
  t: (key: string, named: Record<string, string>) => string
): boolean {
  if (canRunFile(path)) return true
  message.error(
    t('core.timeline.bin.badFile', {
      type: fileType(path) || '?',
      types: SCRIPT_FILE_TYPES.join(', '),
    })
  )
  return false
}

/** 选一个脚本文件；取消和跑不了都是 null。 */
export function useScriptFile() {
  const { t } = useI18n()

  async function pickScriptFile(): Promise<string | null> {
    const path = (await window.electronAPI.selectFile(scriptFileFilters(t)))?.[0]
    return path && checkScriptFile(path, t) ? path : null
  }

  return { pickScriptFile }
}
