import type { AppLocale } from '@/i18n'
import { beginAnalyticsOperation } from '@/utils/analytics'
import type { AnalyticsEventProps } from '@/types/analytics'

export const MAS_QQ_GROUP_URL = 'https://qm.qq.com/q/bd9fISNoME'

export const MAS_DOC_URLS = {
  plans: 'https://doc.auto-mas.top/docs/task-scheduler.html',
  emulator: 'https://doc.auto-mas.top/docs/advanced-features/emulator.html',
  scripts: 'https://doc.auto-mas.top/docs/script-guide/',
  gameSign: 'https://doc.auto-mas.top/docs/advanced-features/game-sign.html',
  notification: 'https://doc.auto-mas.top/docs/advanced-features/notification.html',
  appearance: 'https://doc.auto-mas.top/docs/advanced-features/appearance.html',
  /** 通用脚本「转为 MFW」提示里的说明链接（MFW 编辑页由插件提供，不走 scriptTypes） */
  maafw: 'https://doc.auto-mas.top/docs/script-guide/maafw.html',
  scriptTypes: {
    MAA: 'https://doc.auto-mas.top/docs/script-guide/maa.html',
    SRC: 'https://doc.auto-mas.top/docs/script-guide/general.html',
    MaaEnd: 'https://doc.auto-mas.top/docs/script-guide/maaend.html',
    M9A: 'https://doc.auto-mas.top/docs/script-guide/m9a.html',
    HSR: 'https://doc.auto-mas.top/docs/script-guide/hsr.html',
    General: 'https://doc.auto-mas.top/docs/script-guide/general.html',
    Okww: 'https://doc.auto-mas.top/docs/script-guide/okww.html',
  },
} as const

/**
 * 文档站地址按界面语言本地化。
 * 文档站（doc.auto-mas.top）当前有中文与英文两版：英文路径带 /en 前缀，
 * 日文尚无对应文档版，回退到中文路径。
 */
export function localizeDocUrl(url: string, locale: AppLocale): string {
  if (locale === 'en-US') {
    return url.replace('https://doc.auto-mas.top/docs/', 'https://doc.auto-mas.top/en/docs/')
  }
  return url
}

/**
 * 在系统默认浏览器中打开URL
 * @param url 要打开的URL
 * @returns Promise<boolean> 是否成功打开
 */
export async function openExternalUrl(url: string): Promise<boolean> {
  try {
    if (window.electronAPI && window.electronAPI.openUrl) {
      const result = await window.electronAPI.openUrl(url)
      return result.success
    } else {
      // 如果不在Electron环境中，使用普通的window.open
      window.open(url, '_blank')
      return true
    }
  } catch (error) {
    window.electronAPI?.getLogger('外部链接').error(`打开链接失败: ${String(error)}`)
    return false
  }
}

/** 仅供明确的内置帮助入口调用；普通外链函数不参与采集。 */
export async function openHelpLink(
  url: string,
  link_kind: AnalyticsEventProps['help_link_requested']['link_kind'],
  entry_source: AnalyticsEventProps['help_link_requested']['entry_source'] = 'other'
): Promise<boolean> {
  const telemetry = beginAnalyticsOperation('help_link_requested')
  const result = await openExternalUrl(url)
  telemetry.finish({ link_kind, entry_source, outcome: result ? 'accepted' : 'failure' })
  return result
}

/**
 * 为 <a> 标签添加点击事件处理，使用系统浏览器打开链接
 * @param event 点击事件
 */
export function handleExternalLink(event: MouseEvent) {
  event.preventDefault()
  const target = event.currentTarget as HTMLAnchorElement
  if (target && target.href) {
    openExternalUrl(target.href)
  }
}
