import { fallbackLocales, normalizeLocale } from '@/core/i18n'

export type DeclarativeI18nScope =
  | 'script'
  | 'user'
  | 'game'
  | 'device'
  | 'plan'
  | 'settings'
  | 'tools'

const hostKeys: Partial<Record<DeclarativeI18nScope, Record<string, string>>> = {
  device: {
    'info.adb_address.label': 'core.games.adbAddress',
  },
  game: {
    'creation.name.label': 'core.games.name',
    'info.name.label': 'core.games.name',
    'info.concurrent_execution.label': 'core.games.concurrent',
    'info.path.label': 'core.games.executable',
    'info.max_wait_time.label': 'core.games.waitTime',
    'info.stable_mode.label': 'core.games.stableMode',
    'info.config_guard.label': 'core.games.configGuard',
    'info.force_kill_before_launch.label': 'core.games.forceBeforeLaunch',
    'info.force_kill_on_close.label': 'core.games.forceClose',
  },
  script: {
    'info.label': 'core.edit.basicInfo',
    'info.name.label': 'core.edit.scriptName',
  },
  user: {
    'info.label': 'core.edit.basicInfo',
    'info.mode.label': 'core.edit.configurationSource',
    'info.mode.tip': 'core.edit.configSourceHintBase',
    'info.mode.options.shared': 'core.edit.script',
    'info.mode.options.independent': 'core.edit.user',
    'info.mode.options.native': 'core.edit.directControl',
    'info.if_quick_config.label': 'core.edit.enableQuickConfiguration',
    'info.name.label': 'core.edit.username',
    'info.name.tip': 'core.edit.usernameTip',
    'info.id.label': 'core.edit.accountId',
    'info.password.label': 'core.edit.password',
    'info.notes.label': 'core.edit.note',
    'info.remained_day.label': 'core.edit.daysLeft',
    'info.config_path.label': 'core.edit.configurationFilePath',
    'info.plan_id.label': 'core.plan.selectLabel',
    'info.script_hooks.label': 'core.comp.extraScripts',
    'info.if_script_before_task.label': 'core.comp.runScriptBeforeTask',
    'info.script_before_task.label': 'core.comp.runScriptBeforeTask',
    'info.if_script_after_task.label': 'core.comp.runScriptAfterTask',
    'info.script_after_task.label': 'core.comp.runScriptAfterTask',
    'info.enabled.label': 'core.edit.enabled',
    'info.enabled.options.on': 'core.edit.enabled3',
    'info.enabled.options.off': 'core.edit.disabled',
    'notify.label': 'core.edit.notificationSettings',
    'notify.enabled.label': 'core.edit.enableNotifications',
    'notify.if_send_mail.label': 'core.edit.emailNotification',
    'notify.if_send_mail.tip': 'core.edit.emailNotificationTip',
    'notify.if_send_statistic.label': 'core.edit.statistics',
    'notify.if_send_statistic.tip': 'core.edit.statisticsTip',
    'notify.if_server_chan.label': 'core.edit.serverchan',
    'notify.if_server_chan.tip': 'core.edit.serverchanTip',
    'notify.server_chan_key.label': 'core.setting.notify.serverChanKey',
    'notify.server_chan_key.tip': 'core.setting.notify.serverChanKeyTip',
    'notify.to_address.label': 'core.edit.recipient',
    'notify.to_address.tip': 'core.edit.recipientTip',
  },
}

export function createDeclarativeI18n(
  t: (key: string, params: Record<string, unknown>, options: { locale: string }) => string,
  te: (key: string, locale: string) => boolean,
  locale: string,
  namespace: string,
  scope: DeclarativeI18nScope
) {
  const locales = new Set([locale, ...fallbackLocales(normalizeLocale(locale))])
  const plugin = /^(plugins\..+)\.config$/.exec(namespace)?.[1]

  function resolve(keys: (string | undefined)[], params: Record<string, unknown> = {}) {
    for (const loc of locales) {
      const key = keys.find(key => key && te(key, loc))
      if (key) return t(key, params, { locale: loc })
    }
  }

  function config(path: string | string[], params?: Record<string, unknown>) {
    const common = hostKeys[scope]
    const keys = [path].flat().flatMap(subpath => {
      const group = /^([^.]+)\.label$/.exec(subpath)?.[1]
      return [
        plugin && `${plugin}.${scope}.config.${subpath}`,
        namespace && `${namespace}.${subpath}`,
        // 兼容以分组名直接存放标题的插件词表。
        namespace && group && `${namespace}.${group}`,
        common && Object.prototype.hasOwnProperty.call(common, subpath)
          ? common[subpath]
          : undefined,
      ]
    })
    return resolve(keys, params)
  }

  return {
    config,
    panel(key: string, params?: Record<string, unknown>) {
      return resolve([plugin && `${plugin}.${key}`], params)
    },
    tip(group: string, hint: { field?: string; description?: string | null }) {
      return config(`${group}.${hint.field}.tip`) ?? hint.description ?? ''
    },
  }
}
