// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import {
  ExecutionSessionFallback,
  ExecutionSessionSpec,
  type SchedulerTaskTree,
  type TaskScriptItem_info,
} from '@/api'
import { testView } from '../../../tests/vueRenderer'
import TaskOverviewPanel from '@/modules/scheduler/TaskOverviewPanel.vue'
import { projectTaskTree } from './taskTreeProjection'
import zh from '../../../../res/i18n/zh_CN.json'

vi.mock('@ant-design/icons-vue', () => ({
  CaretDownOutlined: { render: () => null },
  CaretRightOutlined: { render: () => null },
}))

const main = { kind: ExecutionSessionSpec.kind.MAIN }
const child = { kind: ExecutionSessionSpec.kind.CHILD_SESSION }
const local = { kind: ExecutionSessionSpec.kind.LOCAL_USER, channel_id: 'opaque-chan' }
function tree(rows: TaskScriptItem_info[], current?: string): SchedulerTaskTree {
  return {
    current: { index: current },
    sessionHints: {
      2: { username: 'user3', temporaryKind: local.kind },
      3: { username: 'user4' },
      4: { temporaryKind: child.kind },
    },
    scripts: {
      order: rows.map((_, i) => ({ uid: String(i), type: 'TaskScriptItem' })),
      data: Object.fromEntries(
        rows.map((info, i) => [
          String(i),
          {
            info: { script_id: 'repeated-config', name: 'Entry ' + i, status: '运行', ...info },
            current: { index: 'account' },
            users: {
              order: [{ uid: 'account', type: 'TaskUserItem' }],
              data: { account: { info: { name: 'Account ' + i, status: '运行' } } },
            },
          },
        ])
      ),
    },
  }
}

it('overview and current details follow each runtime UID and display explicit redirection reasons', async () => {
  vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ debug: vi.fn() }) } })
  const rows: TaskScriptItem_info[] = [
    { execution_session: main },
    { execution_session: child },
    {
      execution_session: local,
    },
    {
      execution_session: main,
      execution_session_fallback: {
        requested: local,
        reason: ExecutionSessionFallback.reason.MODE_CHANGED,
      },
    },
    { execution_session: main },
    {
      execution_session: main,
      execution_session_fallback: {
        requested: child,
        reason: ExecutionSessionFallback.reason.PLATFORM_UNSUPPORTED,
      },
    },
  ]
  const snapshot = ref(tree(rows, '2'))
  const view = testView(
    defineComponent(
      () => () =>
        h(TaskOverviewPanel, {
          taskInfo: projectTaskTree(snapshot.value),
          running: true,
        })
    )
  )
  view.stub({
    ATag: 'tag',
    ATooltip: 'tip',
    ACollapse: 'div',
    AList: 'ul',
    AListItem: 'li',
    AFlex: 'div',
    ATypographyText: 'span',
  })
  view.app.component(
    'ACollapsePanel',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('section', [slots.header?.(), slots.default?.()])
    )
  )
  view.app.use(
    createI18n({ legacy: false, locale: 'zh', flatJson: true, messages: { zh: { ...zh } } })
  )
  view.mount()
  try {
    const details = () => view.all().find(n => n.props.class === 'current-details')!
    expect(view.text(details())).toContain('user3（临时）')
    expect(view.text(details())).toContain('Account 2')
    expect(view.text()).not.toContain('opaque-chan')
    expect(
      view
        .all()
        .filter(n => n.tag === 'tag')
        .map(n => view.text(n))
    ).toEqual(expect.arrayContaining(['主桌面', '子会话', 'user3（临时）']))
    expect(
      view.all().some(n => String(n.props.title).includes('原计划：user4。会话模式已更改'))
    ).toBe(true)
    expect(
      view.all().some(n => String(n.props.title).includes('原计划：子会话。该托管不支持'))
    ).toBe(true)
    expect(
      view.all().some(n => String(n.props.title).includes('原计划：子会话。当前系统仅支持主桌面'))
    ).toBe(true)
    snapshot.value = tree(rows, '1')
    await nextTick()
    expect(view.text(details())).toContain('Account 1')
    expect(view.text(details())).toContain('子会话')
    expect(view.text(details())).not.toContain('user3')
    snapshot.value = tree(rows)
    await nextTick()
    expect(details()).toBeUndefined()
    expect(projectTaskTree(tree([{}]))[0]?.session).toBeUndefined()
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
