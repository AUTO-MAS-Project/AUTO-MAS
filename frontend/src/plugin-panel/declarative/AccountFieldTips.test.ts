import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { createSSRApp, h } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { createI18n } from 'vue-i18n'
import Antd from 'ant-design-vue'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import type { AppLocale } from '@/core/i18n'
import deDE from '../../../../res/i18n/de_DE.json'
import enUS from '../../../../res/i18n/en.json'
import jaJP from '../../../../res/i18n/ja.json'
import svSE from '../../../../res/i18n/sv_SE.json'
import zhCN from '../../../../res/i18n/zh_CN.json'
import zhTW from '../../../../res/i18n/zh_TW.json'
import DeclarativeForm from './DeclarativeForm.vue'
import { createDeclarativeI18n } from './declarativeI18n'

vi.mock('@/core/ui/DocLink.vue', () => ({ default: { render: () => null } }))
beforeEach(() => vi.stubGlobal('window', {}))
afterEach(() => vi.unstubAllGlobals())

const catalogs: Record<AppLocale, Record<string, string>> = {
  'de-DE': deDE,
  'en-US': enUS,
  'ja-JP': jaJP,
  'sv-SE': svSE,
  'zh-CN': zhCN,
  'zh-TW': zhTW,
}
const fields = [
  ['info', 'name', '用户名', 'core.edit.usernameTip'],
  ['notify', 'if_send_mail', '是否发送邮件通知', 'core.edit.emailNotificationTip'],
  ['notify', 'to_address', '邮件接收地址', 'core.edit.recipientTip'],
  ['notify', 'if_server_chan', '是否启用 Server 酱', 'core.edit.serverchanTip'],
  ['notify', 'if_send_statistic', '是否发送统计信息', 'core.edit.statisticsTip'],
] as const
const messages = (plugin: Partial<Record<AppLocale, Record<string, string>>> = {}) =>
  Object.fromEntries(
    Object.entries(catalogs).map(([locale, catalog]) => [
      locale,
      { ...catalog, ...plugin[locale as AppLocale] },
    ])
  )

async function render(
  locale: AppLocale,
  plugin: Partial<Record<AppLocale, Record<string, string>>> = {}
) {
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
  const app = createSSRApp(() =>
    h(DeclarativeForm, {
      groups: ['info', 'notify'].map(name => ({
        name,
        hints: fields
          .filter(([group]) => group === name)
          .map(([, field, description]) => ({
            field,
            description,
            component: field.startsWith('if_') ? 'switch' : 'input',
          })),
      })),
      values: {
        info: { name: 'fixture account' },
        notify: {
          if_send_mail: false,
          to_address: '',
          if_server_chan: false,
          if_send_statistic: false,
        },
      },
      uid: 'fixture-account',
      namespace: 'plugins.demo.config',
      scope: 'user',
      userInfoPreset: true,
    })
  )
  app
    .use(Antd)
    .use(VueQueryPlugin, { queryClient: client })
    .use(createI18n({ legacy: false, locale, messages: messages(plugin), missingWarn: false }))
  try {
    return await renderToString(app)
  } finally {
    client.clear()
  }
}

describe('公共账号字段的默认本地化提示', () => {
  it.each(Object.keys(catalogs) as AppLocale[])('%s 提供全部公共提示', locale => {
    const { t, te } = createI18n({ legacy: false, locale, messages: messages() }).global
    const i18n = createDeclarativeI18n(t, te, locale, 'plugins.demo.config', 'user')
    for (const [group, field, description, key] of fields) {
      expect(catalogs[locale][key]).toBeTruthy()
      expect(i18n.tip(group, { field, description })).toBe(catalogs[locale][key])
    }
  })

  it.each([
    [
      'en-US',
      [
        'The name used to identify this account.',
        'Send notifications to this account by email.',
        'Email address to receive notifications.',
        'Enable ServerChan notifications for this account.',
        'Send task results to the notification channels for this account. When disabled, this account receives no task-result notifications.',
      ],
    ],
    [
      'ja-JP',
      [
        'このアカウントを識別するための名前です。',
        'このアカウントにメールで通知を送信します。',
        '通知メールの受信先アドレスです。',
        'このアカウントの ServerChan 通知を有効にします。',
        'このアカウントの通知チャネルにタスク結果を送信します。無効にすると、このアカウントにはタスク結果の通知が届きません。',
      ],
    ],
  ] as const)('%s 的实际账号表单渲染本地化提示而非中文后备', async (locale, tips) => {
    const html = await render(locale)
    for (const tip of tips) expect(html).toContain(`aria-label="${tip}"`)
    for (const [, , description] of fields)
      expect(html).not.toContain(`aria-label="${description}"`)
  })

  it('同语言的插件自定义提示优先，空提示可隐藏；缺当前语言词条时使用宿主提示', async () => {
    const html = await render('en-US', {
      'en-US': {
        'plugins.demo.config.info.name.tip': 'Shared account title tip',
        'plugins.demo.user.config.info.name.tip': 'Specialized account title tip',
        'plugins.demo.user.config.notify.if_send_mail.tip': '',
      },
      'zh-CN': {
        'plugins.demo.user.config.notify.if_server_chan.tip': '只在中文提供的插件提示',
      },
    })
    expect(html).toContain('aria-label="Specialized account title tip"')
    expect(html).not.toContain('aria-label="Shared account title tip"')
    expect(html).not.toContain('aria-label="The name used to identify this account."')
    expect(html).not.toContain('aria-label="Send notifications to this account by email."')
    expect(html).not.toContain('aria-label="是否发送邮件通知"')
    expect(html).toContain('aria-label="Enable ServerChan notifications for this account."')
    expect(html).not.toContain('只在中文提供的插件提示')
  })
})
