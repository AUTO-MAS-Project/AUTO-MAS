// 系统级通知常驻订阅
// 模拟器管理的错误提示不属于任何任务或页面，由应用级常驻
// 订阅统一弹出通知（v1.1 由全量 Message 订阅承担，v2 精确路由后需显式订阅）。
// 后端启动期攒下的系统通知（如 M9A 配置迁移结果）也走这里：主连接建立后发一次，
// 正文是多行，逐行显示。

import { h } from 'vue'
import { notification } from 'ant-design-vue'
import { translate as t } from '@/i18n'
import { send } from '@/services/websocket/connection'
import { subscribe, unsubscribe } from '@/services/websocket/subscriptions'
import {
  WS_DESKTOP_SESSION_LOGIN_FINISHED,
  WS_DESKTOP_SESSION_LOGIN_NEEDED,
  WS_EMULATOR_NOTICE,
  WS_ID_EMULATOR_MANAGER,
  WS_ID_MAIN,
  WS_ID_PLUGIN,
  WS_PLUGIN_MESSAGE,
  WS_SYSTEM_NOTICE,
  type WSPluginMessageData,
  type WSSystemNoticeData,
  type WSTaskNoticeData,
} from '@/services/websocket/types'

let subscriptionIds: string[] = []
// 调度器同一时间只等待一个请求。保留其 Promise，重连重投时可复用等待中的选择或最终结果。
let scheduledLogin: { requestId: string; result: Promise<boolean> } | undefined

async function promptDesktopLogin(): Promise<boolean> {
  const { promptScheduledDesktopLogin } = await import('@/composables/useDesktopSessionLogin')
  return (await promptScheduledDesktopLogin()) === true
}

type NoticeLevel = WSTaskNoticeData['level']
type NoticeDescription = string | (() => ReturnType<typeof h>)

const notify = (
  level: NoticeLevel,
  title: string,
  description: NoticeDescription,
  duration: number | null = 4.5
): void => {
  const args = { message: title, description, duration }
  if (level === 'error') {
    notification.error(args)
  } else if (level === 'warning') {
    notification.warning(args)
  } else {
    notification.info(args)
  }
}

const showNotice = (title: string, data: WSTaskNoticeData): void => {
  // 模拟器启动失败可能附上一段修复提示，里面有要照抄的命令：用 pre-wrap 保住换行
  // （否则 antd 会把换行折成空格），并且不自动消失，免得还没看完就关了
  const withHint = data.message.includes('\n')
  notify(
    data.level,
    title,
    withHint ? () => h('div', { style: { whiteSpace: 'pre-wrap' } }, data.message) : data.message,
    withHint ? null : undefined
  )
}

// 迁移结果这类通知一条里有好几行（迁了哪些脚本、停用了谁、丢了什么），
// 用户要能读完才关，所以不自动消失；行数多时给个滚动条而不是撑满屏
const showSystemNotice = (data: WSSystemNoticeData): void => {
  const lines = (
    data.lineKeys?.length ? data.lineKeys.map(key => t(key)) : (data.lines ?? [])
  ).filter(line => typeof line === 'string' && line.trim())
  const description = () =>
    h(
      'div',
      { style: { maxHeight: '60vh', overflowY: 'auto', whiteSpace: 'pre-wrap' } },
      lines.map((line, index) => h('div', { key: index }, line))
    )
  const args = {
    message: data.titleKey ? t(data.titleKey) : data.title,
    description,
    duration: null,
  }
  if (data.level === 'error') {
    notification.error(args)
  } else if (data.level === 'warning') {
    notification.warning(args)
  } else {
    notification.info(args)
  }
}

const pluginNoticeLabels = {
  completed: ['core.plugins.notice.completed', 'Completed'],
  failed: ['core.plugins.notice.failed', 'Task failed'],
  error: ['core.plugins.notice.error', 'Error'],
} as const
const pluginImageDataUrl = /^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$/

const showPluginMessage = (data: WSPluginMessageData): void => {
  const [key, fallbackLabel] = pluginNoticeLabels[data.kind]
  const translated = t(key)
  const label = translated && translated !== key ? translated : fallbackLabel
  const date = new Date(data.date)
  const validDate = !Number.isNaN(date.getTime())
  const image = data.image
  const canShowImage =
    typeof image?.dataUrl === 'string' &&
    pluginImageDataUrl.exec(image.dataUrl)?.[0] === image.dataUrl &&
    image.dataUrl.startsWith(`data:${image.mimeType};base64,`)
  const description = () =>
    h('div', { style: { maxHeight: '60vh', overflowY: 'auto', overflowWrap: 'anywhere' } }, [
      h(
        'time',
        { datetime: validDate ? data.date : undefined },
        validDate ? date.toLocaleString() : data.date
      ),
      h('div', { style: { whiteSpace: 'pre-wrap' } }, data.content),
      canShowImage
        ? h('img', {
            src: image.dataUrl,
            alt: image.alt || data.projectName,
            style: {
              maxWidth: '100%',
              maxHeight: '220px',
              borderRadius: '6px',
              objectFit: 'contain',
              marginTop: '8px',
              display: 'block',
            },
          })
        : null,
    ])
  const completed = data.kind === 'completed'
  const args = {
    message: `[${label}] ${data.projectName}`,
    description,
    duration: completed && !canShowImage && !/[\r\n]/.test(data.content) ? 4.5 : null,
  }
  if (completed) {
    notification.success(args)
  } else {
    notification.error(args)
  }
}

/** 注册系统级通知订阅（幂等），必须在首个主连接建立前调用。 */
export function bootstrapSystemNotices(): void {
  if (subscriptionIds.length > 0) return
  subscriptionIds = [
    subscribe({ id: WS_ID_EMULATOR_MANAGER, type: WS_EMULATOR_NOTICE }, message =>
      showNotice(t('core.emulator2.noticeTitle'), message.data)
    ),
    subscribe({ id: WS_ID_MAIN, type: WS_DESKTOP_SESSION_LOGIN_NEEDED }, async message => {
      const { requestId } = message.data
      if (!requestId) {
        await promptDesktopLogin()
        return
      }
      if (scheduledLogin?.requestId !== requestId) {
        scheduledLogin = { requestId, result: promptDesktopLogin() }
      }
      let retryStartup = false
      try {
        retryStartup = await scheduledLogin.result
      } finally {
        send(WS_ID_MAIN, WS_DESKTOP_SESSION_LOGIN_FINISHED, { requestId, retryStartup })
      }
    }),
    subscribe({ id: WS_ID_MAIN, type: WS_SYSTEM_NOTICE }, message =>
      showSystemNotice(message.data)
    ),
    subscribe({ id: WS_ID_PLUGIN, type: WS_PLUGIN_MESSAGE }, message =>
      showPluginMessage(message.data)
    ),
  ]
}

/** 释放系统级通知订阅（幂等）。 */
export function disposeSystemNotices(): void {
  for (const subscriptionId of subscriptionIds.splice(0)) {
    unsubscribe(subscriptionId)
  }
}
