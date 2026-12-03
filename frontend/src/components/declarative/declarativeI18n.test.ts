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
  it('uses different common labels for managed script and account names', () => {
    expect(resolver('script').config('Info.Name.label')).toBe('托管名称')
    expect(resolver('user').config('Info.Name.label')).toBe('账号名')
    expect(resolver('script').config('Update.Channel.label')).toBe(zhCN['core.edit.updateChannel'])
  })

  it.each([
    { locale: 'zh-CN', stable: '稳定版', beta: '测试版', baahBeta: '公测版', tag: '账号标签' },
    { locale: 'en-US', stable: 'Stable', beta: 'Beta', baahBeta: 'Beta', tag: 'Account tags' },
    {
      locale: 'ja-JP',
      stable: '安定版',
      beta: 'ベータ版',
      baahBeta: 'ベータ版',
      tag: 'アカウントタグ',
    },
  ] as const)(
    'uses plugin translations for update options and account tags in $locale',
    ({ locale, stable, beta, baahBeta, tag }) => {
      for (const plugin of ['maa_adapter', 'bettergi_adapter', 'maaend_adapter']) {
        const namespace = `plugins.${plugin}.config`
        const i18n = resolver(
          'script',
          locale,
          {
            [locale]: {
              [`${namespace}.Update.Channel.options.stable`]: stable,
              [`${namespace}.Update.Channel.options.beta`]: beta,
            },
          },
          namespace
        )
        expect(i18n.config('Update.Channel.options.stable')).toBe(stable)
        expect(i18n.config('Update.Channel.options.beta')).toBe(beta)
      }

      const messages = {
        [locale]: {
          'plugins.baah_adapter.script.config.Update.Channel.options.beta': baahBeta,
          'plugins.baah_adapter.user.config.Info.Tag.label': tag,
        },
      }
      const namespace = 'plugins.baah_adapter.config'
      expect(
        resolver('script', locale, messages, namespace).config('Update.Channel.options.beta')
      ).toBe(baahBeta)
      expect(resolver('user', locale, messages, namespace).config('Info.Tag.label')).toBe(tag)
    }
  )

  it.each(['zh-CN', 'en-US', 'ja-JP'] as const)(
    'leaves update options and account tags unresolved without plugin translations in %s',
    locale => {
      const script = resolver('script', locale, {}, 'plugins.maa_adapter.config')
      expect(script.config('Update.Channel.options.stable')).toBeUndefined()
      expect(script.config('Update.Channel.options.beta')).toBeUndefined()
      const user = resolver('user', locale, {}, 'plugins.baah_adapter.config')
      expect(user.config('Info.Tag.label')).toBeUndefined()
    }
  )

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

  it('uses the field description if the tip has no translation', () => {
    const hint = { field: 'Custom', description: '字段说明' }
    expect(resolver('settings').tip('Custom', hint)).toBe('字段说明')
  })
})
