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
  it('数字单位和零值说明可由插件词表提供，不受固定字段名限制', () => {
    const i = resolver('user', 'zh-CN', {
      'zh-CN': {
        'plugins.demo.user.config.info.Limit.unit': '轮',
        'plugins.demo.user.config.info.Limit.zeroLabel': '不限',
      },
    })
    expect(i.config('info.Limit.unit')).toBe('轮')
    expect(i.config('info.Limit.zeroLabel')).toBe('不限')
    expect(i.config('info.Other.unit')).toBeUndefined()
  })
  it('prefers the current locale to a plugin override in a fallback locale', () => {
    const messages = { 'plugins.demo.config.info.name.label': '插件名称' }
    expect(resolver('script', 'ja-JP', { 'zh-CN': messages }).config('info.name.label')).toBe(
      'マネージドスクリプト名'
    )
  })

  it('prefers the scope override to the shared plugin label in the same locale', () => {
    const messages = {
      'plugins.demo.config.info.name.label': '共享插件名称',
      'plugins.demo.script.config.info.name.label': '脚本插件名称',
    }
    expect(resolver('script', 'zh-CN', { 'zh-CN': messages }).config('info.name.label')).toBe(
      '脚本插件名称'
    )
    expect(resolver('user', 'zh-CN', { 'zh-CN': messages }).config('info.name.label')).toBe(
      '共享插件名称'
    )
  })

  it('非基类字段没有宿主语义兜底，空插件提示仍覆盖字段说明', () => {
    const hint = { field: 'hard_time_limit', description: '字段说明' }
    expect(resolver('script').tip('run', hint)).toBe('字段说明')
    expect(resolver('script').config('run.hard_time_limit.label')).toBeUndefined()
    expect(resolver('script').config('run.proxy_times_limit.zeroLabel')).toBeUndefined()
    expect(resolver('user').config('info.server.label')).toBeUndefined()
    expect(resolver('user').config('info.notes.label')).toBeUndefined()
    const messages = { 'plugins.demo.script.config.run.hard_time_limit.tip': '' }
    expect(resolver('script', 'zh-CN', { 'zh-CN': messages }).tip('run', hint)).toBe('')
  })
})
