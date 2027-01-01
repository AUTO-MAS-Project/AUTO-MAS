import { cloneVNode, defineComponent, h, type VNode } from 'vue'
import { createI18n } from 'vue-i18n'
import {
  createMemoryHistory,
  createRouter,
  type RouteLocationNormalized,
  RouterView,
} from 'vue-router'
import { VueQueryPlugin, type QueryClient } from '@tanstack/vue-query'
import { genericEditorRoutes } from '@/modules/scripts/scriptEditorRoutes'
import { registerEditorNavigation, routeViewKey } from '@/core/navigation/editorNavigation'
import { fire, testView } from './vueRenderer'

/** 走真实路由、表单和锁，AntD 控件在 Node 渲染器中保留插槽和事件。 */
export async function editorView(path: string, client: QueryClient) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      ...genericEditorRoutes,
      { path: '/plans', component: () => import('@/modules/plan/index.vue') },
      {
        path: '/plan',
        component: () => import('@/modules/scripts/configEditor/ConfigEditor.vue'),
        props: { mode: 'plan', planId: 'p' },
      },
      { path: '/scripts', name: 'Scripts', component: { render: () => null } },
    ],
  })
  registerEditorNavigation(router)
  await router.push(path)
  // 与 AppLayout 使用相同的实例复用规则。
  const renderPage = ({ Component, route }: { Component: VNode; route: RouteLocationNormalized }) =>
    cloneVNode(Component, { key: routeViewKey(route) })
  const view = testView(defineComponent(() => () => h(RouterView, null, { default: renderPage })))
  view.stub({
    ABreadcrumb: 'nav',
    ABreadcrumbItem: 'span',
    AButton: 'button',
    AMenu: 'menu',
    AMenuItem: 'button',
    ASteps: 'steps',
    AInput: 'input',
    AInputNumber: 'input',
    ASelect: 'select',
    AFlex: 'div',
    ASpace: 'div',
    ASpin: 'div',
    NoData: 'empty',
  })
  view.app.component(
    'ASwitch',
    defineComponent({
      inheritAttrs: false,
      props: {
        checked: { type: Boolean, default: false },
        disabled: { type: Boolean, default: false },
        checkedChildren: { type: String, default: undefined },
        unCheckedChildren: { type: String, default: undefined },
      },
      emits: ['change', 'update:checked'],
      setup(props, { attrs, emit }) {
        return () =>
          h(
            'button',
            {
              ...attrs,
              type: 'button',
              role: 'switch',
              'aria-checked': props.checked,
              disabled: props.disabled,
              onClick: () => {
                if (props.disabled) return
                const next = !props.checked
                emit('update:checked', next)
                emit('change', next)
              },
            },
            props.checked ? props.checkedChildren : props.unCheckedChildren
          )
      },
    })
  )
  view.app.component(
    'APopover',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('div', [slots.default?.(), slots.content?.()])
    )
  )
  view.app.component(
    'AAlert',
    defineComponent(
      (_, { attrs, slots }) =>
        () =>
          h('aside', [
            slots.message?.() ?? (attrs.message as string),
            slots.description?.(),
            slots.default?.(),
            slots.action?.(),
          ])
    )
  )
  view.app.component(
    'ADropdownButton',
    defineComponent({
      inheritAttrs: false,
      setup(_, { attrs, slots }) {
        return () => h('split-button', [h('button', attrs, slots.default?.()), slots.overlay?.()])
      },
    })
  )
  view.app.component(
    'AModal',
    defineComponent({
      name: 'AModal',
      inheritAttrs: false,
      props: {
        open: { type: Boolean, default: false },
        title: { type: String, default: undefined },
        closable: { type: Boolean, default: true },
        keyboard: { type: Boolean, default: true },
        maskClosable: { type: Boolean, default: true },
        zIndex: { type: Number, default: undefined },
        wrapClassName: { type: String, default: undefined },
      },
      setup(props, { slots, attrs }) {
        return () =>
          props.open
            ? h('div', { ...attrs, role: 'dialog', 'aria-modal': 'true', ...props }, [
                slots.title ? slots.title() : props.title ? h('div', props.title) : null,
                slots.default?.(),
                slots.footer?.(),
              ])
            : null
      },
    })
  )
  view.app
    .use(router)
    .use(VueQueryPlugin, { queryClient: client })
    .use(
      createI18n({
        legacy: false,
        locale: 'en',
        missingWarn: false,
        fallbackWarn: false,
      })
    )
  const click = (label: string) => fire(view.find('button', label)!, 'onClick')
  return { ...view, router, click }
}
