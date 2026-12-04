// @vitest-environment vue-client
import { defineComponent, h, nextTick, ref } from 'vue'
import { describe, expect, it, vi } from 'vite-plus/test'
import { createI18n } from 'vue-i18n'
import { fire, testView } from '../../../tests/vueRenderer'
import NativeGuiSessionModal from './NativeGuiSessionModal.vue'

vi.mock('ant-design-vue', () => {
  const ModalContextHolder = defineComponent({
    name: 'ModalContextHolder',
    setup: () => () => null,
  })
  const confirm = vi.fn()
  return {
    Modal: {
      confirm,
      useModal: () => [{ confirm }, ModalContextHolder],
    },
  }
})

function mountModal(initial: {
  mode: 'config' | 'view' | null
  stopping?: boolean
  subtitle?: string
}) {
  const mode = ref<'config' | 'view' | null>(initial.mode)
  const stopping = ref(initial.stopping ?? false)
  const subtitle = ref(initial.subtitle)
  const onFinish = vi.fn()

  const view = testView(
    defineComponent(
      () => () =>
        h(NativeGuiSessionModal, {
          mode: mode.value,
          stopping: stopping.value,
          subtitle: subtitle.value,
          onFinish,
        })
    )
  )
  view.stub({ AButton: 'button', ASpace: 'div' })
  view.app.component(
    'AModal',
    defineComponent({
      name: 'AModal',
      inheritAttrs: false,
      props: {
        open: { type: Boolean, default: false },
        closable: { type: Boolean, default: true },
        keyboard: { type: Boolean, default: true },
        maskClosable: { type: Boolean, default: true },
        zIndex: { type: Number, default: undefined },
        wrapClassName: { type: String, default: undefined },
      },
      setup(props, { slots, attrs }) {
        return () =>
          props.open
            ? h('div', { ...attrs, role: 'dialog', ...props }, [
                slots.title?.(),
                slots.default?.(),
                slots.footer?.(),
              ])
            : null
      },
    })
  )
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'en',
      missingWarn: false,
      fallbackWarn: false,
    })
  )
  view.mount()
  return { view, mode, stopping, subtitle, onFinish }
}

describe('NativeGuiSessionModal', () => {
  it('mode 为 null 时不渲染弹窗', () => {
    const { view } = mountModal({ mode: null })
    try {
      expect(view.all().find(node => node.props.role === 'dialog')).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  it('config 态展示正在配置与保存并关闭，禁用误关入口并透传 nested 层级', async () => {
    const { view, onFinish } = mountModal({
      mode: 'config',
      subtitle: 'ZzzOd · 官服主号',
    })
    try {
      const dialog = view.all().find(node => node.props.role === 'dialog')!
      expect(dialog).toBeDefined()
      expect(dialog.props.closable).toBe(false)
      expect(dialog.props.keyboard).toBe(false)
      expect(dialog.props.maskClosable).toBe(false)
      expect(dialog.props.zIndex).toBe(1050)
      expect(view.text(dialog)).toContain('core.edit.configuring')
      expect(view.text(dialog)).toContain('ZzzOd · 官服主号')
      expect(view.text(dialog)).toContain('core.edit.nativeGuiSession.configDescription')

      const btn = view.find('button', 'core.scripts.mask.saveConfig')!
      expect(btn).toBeDefined()
      await fire(btn, 'onClick')
      expect(onFinish).toHaveBeenCalledTimes(1)
    } finally {
      view.app.unmount()
    }
  })

  it('view 态展示正在查看脚本配置与关闭查看，stopping 时禁用重复点击并播报状态', async () => {
    const { view, stopping, onFinish } = mountModal({
      mode: 'view',
      stopping: false,
      subtitle: 'ZzzOd · 官服主号',
    })
    try {
      const dialog = view.all().find(node => node.props.role === 'dialog')!
      expect(view.text(dialog)).toContain('core.edit.generalViewingTitle')
      expect(view.text(dialog)).toContain('core.edit.nativeGuiSession.viewDescription')
      const btn = view.find('button', 'core.edit.generalViewClose')!
      expect(btn).toBeDefined()

      stopping.value = true
      await nextTick()
      expect(btn.props.disabled).toBe(true)
      expect(btn.props.loading).toBe(true)
      const status = view.all(dialog).find(node => node.props.role === 'status')!
      expect(status).toBeDefined()
      expect(view.text(status)).toContain('core.edit.nativeGuiSession.closingView')

      await fire(btn, 'onClick')
      expect(onFinish).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
    }
  })
})
