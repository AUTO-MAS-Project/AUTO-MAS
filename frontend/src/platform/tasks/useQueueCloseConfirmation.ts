import { openConfirm } from '../../shared/composables/useConfirm'
import { translate as t } from '@/platform/i18n'
import { getTaskRuntimeStates } from './useTaskRuntimeState'

// 关闭判断读取常驻运行状态，不从持久化的界面草稿推断运行结果。
export const hasRunningTasks = (): boolean =>
  getTaskRuntimeStates().some(task => task.phase !== 'completed')

export const confirmCloseIfRunningTasks = (): Promise<boolean> => {
  if (!hasRunningTasks()) return Promise.resolve(true)

  return openConfirm({
    tone: 'danger',
    title: t('bootstrap.comp.confirmExit'),
    description: t('bootstrap.comp.queueStillRunningClose'),
    okText: t('bootstrap.comp.confirmExit'),
    cancelText: t('bootstrap.comp.cancel'),
  })
}
