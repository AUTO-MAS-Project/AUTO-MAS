// @vitest-environment vue-client
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { defineComponent, h, nextTick } from 'vue'
import { CancelablePromise } from '@/api/core/CancelablePromise'
import type { SessionOptionsOut } from '@/api/models/SessionOptionsOut'
import { ExecutionSessionService } from '@/api/services/ExecutionSessionService'
import { testView } from '../../../tests/vueRenderer'
import ExecutionSessionSelect from './ExecutionSessionSelect.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

const flush = async () => {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

const optionResponse = (disabled: boolean): SessionOptionsOut => ({
  code: 200,
  status: 'success',
  message: 'ok',
  data: [
    { value: 'main', label: '主桌面', disabled: false, disabled_reason: null },
    {
      value: 'local_user:user3',
      label: 'user3 会话',
      disabled,
      disabled_reason: disabled ? ('unsupported' as const) : null,
    },
  ],
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('ExecutionSessionSelect', () => {
  it('展开下拉框时重新查询托管能力，关闭时不重复请求', async () => {
    const fetchOptions = vi
      .spyOn(ExecutionSessionService, 'executionSessionOptionsApiExecutionSessionOptionsGet')
      .mockResolvedValueOnce(optionResponse(true))
      .mockResolvedValueOnce(optionResponse(false))

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const view = testView(
      defineComponent({
        setup: () => () =>
          h(ExecutionSessionSelect, {
            scope: 'script',
            scriptId: 'script-1',
            value: 'main',
          }),
      })
    )
    view.app.use(VueQueryPlugin, { queryClient: client })
    let selectProps: {
      options?: Array<{ value: string; label: string; disabled?: boolean }>
      onDropdownVisibleChange?: (open: boolean) => void
    } = {}
    view.app.component(
      'ASelect',
      defineComponent({
        props: ['value', 'options', 'loading', 'disabled', 'status', 'size'],
        emits: ['change', 'dropdown-visible-change'],
        setup(props, { emit }) {
          return () => {
            selectProps = {
              options: props.options,
              onDropdownVisibleChange: (open: boolean) => emit('dropdown-visible-change', open),
            }
            return h('select')
          }
        },
      })
    )
    view.mount()
    try {
      await flush()
      expect(fetchOptions).toHaveBeenCalledTimes(1)
      expect(fetchOptions).toHaveBeenLastCalledWith('script', 'script-1')
      expect(selectProps.options?.find(item => item.value === 'local_user:user3')?.disabled).toBe(
        true
      )

      selectProps.onDropdownVisibleChange?.(false)
      await flush()
      expect(fetchOptions).toHaveBeenCalledTimes(1)

      selectProps.onDropdownVisibleChange?.(true)
      await flush()
      expect(fetchOptions).toHaveBeenCalledTimes(2)
      expect(selectProps.options?.find(item => item.value === 'local_user:user3')).toMatchObject({
        disabled: false,
        label: 'user3 会话 · bootstrap.desktopSession.runtimeCheckHint',
      })
      expect(selectProps.options?.find(item => item.value === 'main')?.label).toBe(
        'bootstrap.desktopSession.mainFallbackMainGroup'
      )
    } finally {
      view.app.unmount()
      client.clear()
    }
  })

  it('查询进行中再次展开下拉框不会重复发起请求', async () => {
    let resolveSecond!: (value: ReturnType<typeof optionResponse>) => void
    const second = new CancelablePromise<ReturnType<typeof optionResponse>>(resolve => {
      resolveSecond = resolve
    })
    const fetchOptions = vi
      .spyOn(ExecutionSessionService, 'executionSessionOptionsApiExecutionSessionOptionsGet')
      .mockResolvedValueOnce(optionResponse(true))
      .mockReturnValueOnce(second)

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const view = testView(
      defineComponent({
        setup: () => () =>
          h(ExecutionSessionSelect, {
            scope: 'script',
            scriptId: 'script-2',
            value: 'main',
          }),
      })
    )
    view.app.use(VueQueryPlugin, { queryClient: client })
    let onDropdownVisibleChange: ((open: boolean) => void) | undefined
    view.app.component(
      'ASelect',
      defineComponent({
        props: ['value', 'options', 'loading', 'disabled', 'status', 'size'],
        emits: ['change', 'dropdown-visible-change'],
        setup(_props, { emit }) {
          return () => {
            onDropdownVisibleChange = (open: boolean) => emit('dropdown-visible-change', open)
            return h('select')
          }
        },
      })
    )
    view.mount()
    try {
      await flush()
      expect(fetchOptions).toHaveBeenCalledTimes(1)

      onDropdownVisibleChange?.(true)
      onDropdownVisibleChange?.(true)
      await flush()
      expect(fetchOptions).toHaveBeenCalledTimes(2)

      resolveSecond(optionResponse(false))
      await flush()
    } finally {
      view.app.unmount()
      client.clear()
    }
  })
})
