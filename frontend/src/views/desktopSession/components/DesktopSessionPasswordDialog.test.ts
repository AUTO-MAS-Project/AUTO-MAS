// @vitest-environment vue-client
import { defineComponent, h } from 'vue'
import { expect, it, vi } from 'vite-plus/test'
import { fire, testView } from '../../../../tests/vueRenderer'
import type { SessionAccountSource } from '@/shared/services/websocket/types'
import DesktopSessionPasswordDialog from '@/components/shared/DesktopSessionPasswordDialog.vue'

const confirm = vi.hoisted(() => vi.fn())
vi.mock('@/shared/composables/useConfirm', () => ({ openConfirm: confirm }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/components/ui', () => ({
  AppModal: defineComponent(
    (_, { slots }) =>
      () =>
        h('modal', slots.default?.())
  ),
}))

const key = (leaf: string) => 'bootstrap.desktopSession.' + leaf

function mountDialog(accountSource: SessionAccountSource) {
  const submit = vi.fn()
  const view = testView(
    defineComponent(
      () => () =>
        h(DesktopSessionPasswordDialog, {
          open: true,
          accountSource,
          helloOnly: true,
          limitBlankPassword: true,
          credsspReady: false,
          onSubmit: submit,
        })
    )
  )
  view.stub({
    'a-flex': 'flex',
    'a-typography-text': 'text',
    'a-input-password': 'password',
    'a-space': 'space',
    'a-checkbox': 'checkbox',
    'a-alert': 'alert',
  })
  view.mount()
  return { ...view, submit }
}

it.each(['local', 'microsoft', 'active_directory', 'entra', 'other', 'unknown'] as const)(
  '按账户类型显示密码说明和占位提示 %s',
  accountSource => {
    const view = mountDialog(accountSource)
    try {
      const account = accountSource === 'other' ? 'unknown' : accountSource
      expect(view.text()).toContain(key('accountHints.' + account))
      expect(view.find('password')?.props.placeholder).toBe(key('passwordPlaceholders.' + account))
      expect(view.text().includes(key('helloOnlyHint'))).toBe(accountSource === 'microsoft')
    } finally {
      view.app.unmount()
    }
  }
)

it('先确认无密码警告，两个无密码选项互斥，并在委派提权前确认', async () => {
  const view = mountDialog('local')
  const checkbox = (label: string) => view.find('checkbox', key(label))!
  try {
    await fire(view.find('password')!, 'onUpdate:value', 'test-password')
    confirm.mockResolvedValueOnce(false)
    await fire(checkbox('passwordless'), 'onChange', { target: { checked: true } })
    await vi.waitFor(() => expect(checkbox('passwordless').props.disabled).toBe(false))
    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({
        tone: 'warning',
        description: key('passwordlessWarning'),
        okText: key('confirmContinue'),
      })
    )
    expect(checkbox('passwordless').props.checked).toBe(false)
    expect(view.find('password')?.props.value).toBe('test-password')

    confirm.mockResolvedValueOnce(true)
    await fire(checkbox('passwordless'), 'onChange', { target: { checked: true } })
    await vi.waitFor(() => expect(checkbox('passwordless').props.checked).toBe(true))
    expect(checkbox('credssp').props.checked).toBe(false)
    expect(view.find('password')).toBeUndefined()
    expect(view.text()).toContain(key('accountLabels.local'))
    expect(view.text()).not.toContain(key('accountHints.local'))
    expect(view.find('alert')?.props.description).toBe(key('blankPasswordHint'))

    await fire(checkbox('credssp'), 'onChange', { target: { checked: true } })
    expect(checkbox('passwordless').props.checked).toBe(false)
    expect(checkbox('credssp').props.checked).toBe(true)
    expect(view.text()).toContain(key('accountLabels.local'))
    expect(view.text()).not.toContain(key('accountHints.local'))
    confirm.mockResolvedValueOnce(true)
    await fire(view.find('modal')!, 'onOk')
    await vi.waitFor(() =>
      expect(view.submit).toHaveBeenCalledWith({
        authMode: 'credssp',
        password: undefined,
        approveCredssp: true,
      })
    )
    await fire(checkbox('credssp'), 'onChange', { target: { checked: false } })
    expect(view.find('password')?.props.value).toBe('')
    expect(view.text()).toContain(key('accountHints.local'))
  } finally {
    view.app.unmount()
  }
})
