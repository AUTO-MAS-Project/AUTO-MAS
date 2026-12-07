import { describe, expect, it } from 'vite-plus/test'
import { createI18n } from 'vue-i18n'
import enUS from '../../../../res/i18n/en.json'
import zhCN from '../../../../res/i18n/zh_CN.json'
import jaJP from '../../../../res/i18n/ja.json'
import { createDeclarativeI18n, type DeclarativeI18nScope } from './declarativeI18n'
import type { AppLocale } from '@/i18n'

function resolver(
  scope: DeclarativeI18nScope,
  locale: AppLocale = 'zh-CN',
  pluginMessages: Partial<Record<AppLocale, Record<string, string>>> = {},
  namespace = 'plugins.demo.config'
) {
  const messages: Record<string, Record<string, string>> = {
    'zh-CN': { ...zhCN, ...pluginMessages['zh-CN'] },
    'en-US': { ...enUS, ...pluginMessages['en-US'] },
    'ja-JP': { ...jaJP, ...pluginMessages['ja-JP'] },
  }
  const { t, te } = createI18n({ legacy: false, locale, messages }).global
  return createDeclarativeI18n(t, te, locale, namespace, scope)
}

describe('declarative i18n', () => {
  it('prefers the current locale to a plugin override in a fallback locale', () => {
    const messages = { 'plugins.demo.config.Info.Name.label': '插件名称' }
    expect(resolver('script', 'ja-JP', { 'zh-CN': messages }).config('Info.Name.label')).toBe(
      'マネージドスクリプト名'
    )
  })

  it('prefers the scope override to the shared plugin label in the same locale', () => {
    const messages = {
      'plugins.demo.config.Info.Name.label': '共享插件名称',
      'plugins.demo.script.config.Info.Name.label': '脚本插件名称',
    }
    expect(resolver('script', 'zh-CN', { 'zh-CN': messages }).config('Info.Name.label')).toBe(
      '脚本插件名称'
    )
    expect(resolver('user', 'zh-CN', { 'zh-CN': messages }).config('Info.Name.label')).toBe(
      '共享插件名称'
    )
  })

  it('honors an empty plugin tip even with a common tip and field description', () => {
    const hint = { field: 'HardTimeLimit', description: '字段说明' }
    expect(resolver('script').tip('Run', hint)).toContain('全部重试')
    const messages = { 'plugins.demo.script.config.Run.HardTimeLimit.tip': '' }
    expect(resolver('script', 'zh-CN', { 'zh-CN': messages }).tip('Run', hint)).toBe('')
  })

})
