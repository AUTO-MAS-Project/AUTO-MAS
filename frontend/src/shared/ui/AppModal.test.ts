// @vitest-environment vue-client
import { defineComponent, h, nextTick, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { testView } from '../../../tests/vueRenderer'
import AppModal from './AppModal.vue'

const confirmCalls: Array<() => Promise<void>> = []

vi.mock('ant-design-vue', () => ({
  Modal: {
    useModal: () => [
      {
        confirm: ({ onOk }: { onOk: () => Promise<void> }) => {
          confirmCalls.push(onOk)
          return { update: vi.fn(), destroy: vi.fn() }
        },
      },
      () => null,
    ],
  },
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

function mountParent() {
  const open = ref(true)
  const submitting = ref(false)
  const sessionKey = ref('doc-1')
  const onParentCancel = vi.fn()
  const modalRef = ref<{ requestClose: () => Promise<boolean> } | null>(null)

  const Parent = defineComponent({
    setup() {
      return () =>
        h(AppModal, {
          ref: modalRef,
          open: open.value,
          'onUpdate:open': (value: boolean) => {
            open.value = value
          },
          dirty: true,
          submitting: submitting.value,
          sessionKey: sessionKey.value,
          title: '编辑配置',
          onCancel: onParentCancel,
        })
    },
  })

  const view = testView(Parent)
  view.stub({ 'a-modal': 'modal', 'a-space': 'space', 'a-button': 'button' })
  view.mount()

  return {
    open,
    submitting,
    sessionKey,
    onParentCancel,
    requestClose: () => {
      if (!modalRef.value) throw new Error('AppModal ref not mounted')
      return modalRef.value.requestClose()
    },
    unmount: () => view.app.unmount(),
  }
}

describe('AppModal 父子绑定关闭保护', () => {
  beforeEach(() => {
    confirmCalls.length = 0
  })

  it('父组件在同一更新轮次先关再开并切换 sessionKey 时，旧确认不能关闭新编辑', async () => {
    const ctx = mountParent()

    // 对 doc-1 触发关闭，弹出第一份待决确认
    const firstClose = ctx.requestClose()
    expect(confirmCalls).toHaveLength(1)
    const firstOnOk = confirmCalls[0]!

    // 父组件在同一 tick 内先关再开并切到 doc-2：Vue 合并 open 更新后子组件仍看到 open=true，靠 sessionKey 区分会话
    ctx.open.value = false
    ctx.open.value = true
    ctx.sessionKey.value = 'doc-2'
    await nextTick()

    // 旧确认点「确定」后，不应关掉已经切到 doc-2 的新窗口
    await firstOnOk()
    await expect(firstClose).resolves.toBe(false)
    await nextTick()
    expect(ctx.open.value).toBe(true)
    expect(ctx.onParentCancel).not.toHaveBeenCalled()

    // doc-2 自己触发关闭可正常弹新确认并关闭
    const secondClose = ctx.requestClose()
    expect(confirmCalls).toHaveLength(2)
    await confirmCalls[1]!()
    await expect(secondClose).resolves.toBe(true)
    await nextTick()
    expect(ctx.open.value).toBe(false)
    expect(ctx.onParentCancel).toHaveBeenCalledTimes(1)

    ctx.unmount()
  })

  it('等确认期间父组件开始提交时，旧确认不会关闭正在保存的弹窗', async () => {
    const ctx = mountParent()

    const pendingClose = ctx.requestClose()
    expect(confirmCalls).toHaveLength(1)
    const firstOnOk = confirmCalls[0]!

    ctx.submitting.value = true
    await nextTick()

    await firstOnOk()
    await expect(pendingClose).resolves.toBe(false)
    await nextTick()
    expect(ctx.open.value).toBe(true)
    expect(ctx.onParentCancel).not.toHaveBeenCalled()

    ctx.unmount()
  })
})
