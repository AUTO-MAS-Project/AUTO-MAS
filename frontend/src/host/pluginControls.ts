import {
  computed,
  defineComponent,
  h,
  onBeforeUnmount,
  ref,
  watch,
  type Component,
  type PropType,
} from 'vue'
import DeclarativeControl from '@/components/declarative/DeclarativeControl.vue'
import { useSaveQueue } from '@/composables/useSaveQueue'
import type { PluginPanelContext, PluginUiSaveResult } from './usePluginUiRuntime'
import { getPanelWriter } from './panelRuntime'
import {
  DEFAULT_DROPDOWN_LIST_HEIGHT,
  DEFAULT_DROPDOWN_OVERLAY_STYLE,
  resolvePluginPopupContainer,
} from './popupContainer'

export { DEFAULT_DROPDOWN_LIST_HEIGHT, DEFAULT_DROPDOWN_OVERLAY_STYLE, resolvePluginPopupContainer }

const CONTROL_NAME_PATTERN = /^[a-z0-9][a-z0-9_-]{1,63}$/
const VALUE_TYPES = new Set(['string', 'number', 'boolean', 'array', 'object', 'any'] as const)

export type PluginControlValueType = 'string' | 'number' | 'boolean' | 'array' | 'object' | 'any'

export interface CustomControlSpec {
  name: string
  component: Component
  valueType: PluginControlValueType
  validateValue?: (value: unknown) => boolean
}

export class PluginControlContractError extends Error {
  readonly code: string
  readonly controlName: string
  readonly expected: string

  constructor(code: string, controlName: string, message: string, expected: string) {
    super(`[PluginControl:${controlName}] ${message}（规范：${expected}）`)
    this.name = 'PluginControlContractError'
    this.code = code
    this.controlName = controlName
    this.expected = expected
  }
}

function matchesValueType(value: unknown, valueType: PluginControlValueType): boolean {
  if (valueType === 'any' || value === null) return true
  if (valueType === 'array') return Array.isArray(value)
  if (valueType === 'object') {
    return typeof value === 'object' && !Array.isArray(value)
  }
  if (valueType === 'number') {
    return typeof value === 'number' && Number.isFinite(value)
  }
  return typeof value === valueType
}

function assertValidSpec(spec: CustomControlSpec): void {
  const rawName = typeof spec?.name === 'string' ? spec.name : ''
  if (!CONTROL_NAME_PATTERN.test(rawName)) {
    throw new PluginControlContractError(
      'UI_CONTROL_INVALID_NAME',
      rawName || '<unnamed>',
      `自定义控件名称非法: ${String(spec?.name)}`,
      '名称须匹配 /^[a-z0-9][a-z0-9_-]{1,63}$/'
    )
  }
  if (
    !spec.component ||
    (typeof spec.component !== 'object' && typeof spec.component !== 'function')
  ) {
    throw new PluginControlContractError(
      'UI_CONTROL_INVALID_COMPONENT',
      rawName,
      '自定义控件未提供有效 Vue 组件',
      '传入合法 Vue 组件对象或函数组件'
    )
  }
  if (!VALUE_TYPES.has(spec.valueType)) {
    throw new PluginControlContractError(
      'UI_CONTROL_INVALID_VALUE_TYPE',
      rawName,
      `不支持的 valueType: ${String(spec.valueType)}`,
      '使用 string | number | boolean | array | object | any'
    )
  }
  if (spec.validateValue !== undefined && typeof spec.validateValue !== 'function') {
    throw new PluginControlContractError(
      'UI_CONTROL_INVALID_VALIDATOR',
      rawName,
      'validateValue 必须是函数',
      '省略 validateValue 或传入 (value: unknown) => boolean'
    )
  }
}

export function createCustomControl(spec: CustomControlSpec): Component {
  assertValidSpec(spec)

  return defineComponent({
    name: `MasPluginControl(${spec.name})`,
    props: {
      panel: {
        type: Object as PropType<PluginPanelContext>,
        required: true,
      },
      group: {
        type: String,
        required: true,
      },
      field: {
        type: String,
        required: true,
      },
      disabled: {
        type: Boolean,
        default: false,
      },
      controlProps: {
        type: Object as PropType<Record<string, unknown>>,
        default: () => ({}),
      },
    },
    emits: {
      saved: (_result: PluginUiSaveResult) => true,
      contractError: (_error: PluginControlContractError) => true,
    },
    setup(props, { emit }) {
      const hasPendingDraft = ref(false)
      const latestDraftValue = ref<unknown>(undefined)
      const { enqueue } = useSaveQueue()
      let queueEpoch = 0
      let draftSeq = 0
      let isMounted = true
      let possibleReadback: number | undefined

      const invalidateQueue = () => {
        queueEpoch += 1
        draftSeq += 1
        hasPendingDraft.value = false
        latestDraftValue.value = undefined
      }

      // 同步监听面板实例、激活批次、目标配置与字段绑定变化：
      // 任何上下文切换都立即作废队列中尚未执行的写入。
      watch(
        [
          () => props.panel,
          () => props.panel?.mount?.activationId,
          () => props.panel?.target?.configUid,
          () => props.group,
          () => props.field,
        ],
        invalidateQueue,
        { flush: 'sync' }
      )

      // 只暂缓一次可能属于当前 commit 的版本变化，等保存结果确认来源。
      watch(
        () => props.panel?.configRevision?.value,
        revision => {
          if (revision !== possibleReadback) invalidateQueue()
          possibleReadback = undefined
        },
        { flush: 'sync' }
      )

      onBeforeUnmount(() => {
        isMounted = false
        invalidateQueue()
      })

      const resolvePanelWriter = () => {
        const write = props.panel && getPanelWriter(props.panel)
        if (!write) {
          throw new PluginControlContractError(
            'UI_CONTROL_MISSING_PANEL',
            spec.name,
            '调用自定义控件时缺少有效的 panel 上下文',
            '必须透传宿主注入的 :panel 上下文对象'
          )
        }
        return write
      }

      const resolveDeclaredHint = () => {
        if (!props.group.trim() || !props.field.trim()) {
          throw new PluginControlContractError(
            'UI_CONTROL_MISSING_TARGET',
            spec.name,
            `缺少有效的配置目标 group="${props.group}" field="${props.field}"`,
            '必须绑定非空的声明式配置 group 与 field'
          )
        }
        const matchedGroup = props.panel.groups.value.find(g => g.name === props.group)
        const matchedHint = matchedGroup?.hints.find(hint => hint.field === props.field)
        if (!matchedHint) {
          throw new PluginControlContractError(
            'UI_CONTROL_UNDECLARED_FIELD',
            spec.name,
            `配置字段 ${props.group}.${props.field} 未在当前面板可见分组中声明`,
            '自定义控件只能读写当前面板声明且授权的 (group, field)'
          )
        }
        return matchedHint
      }

      const currentValue = computed(() => {
        const groupValues = props.panel?.values?.value?.[props.group]
        return groupValues ? groupValues[props.field] : undefined
      })

      const effectiveValue = computed(() =>
        hasPendingDraft.value ? latestDraftValue.value : currentValue.value
      )

      const effectiveDisabled = computed(() => {
        const matchedGroup = props.panel?.groups?.value?.find(g => g.name === props.group)
        const matchedHint = matchedGroup?.hints.find(hint => hint.field === props.field)
        return (
          Boolean(props.disabled) ||
          Boolean(props.panel?.locked?.value) ||
          Boolean(props.panel?.busy?.value) ||
          matchedHint?.editable === false ||
          Boolean(matchedHint?.masked)
        )
      })

      const rejectViolation = (error: PluginControlContractError): PluginUiSaveResult => {
        emit('contractError', error)
        props.panel.notify('error', error.message)
        const failed: PluginUiSaveResult = { ok: false, code: error.code, message: error.message }
        emit('saved', failed)
        return failed
      }

      const validateWrite = (value: unknown): PluginControlContractError | null => {
        const matchedHint = resolveDeclaredHint()
        if (
          matchedHint.editable === false ||
          matchedHint.masked ||
          props.disabled ||
          props.panel.locked.value
        ) {
          return new PluginControlContractError(
            'UI_CONTROL_FIELD_READ_ONLY',
            spec.name,
            `字段 ${props.group}.${props.field} 当前不可编辑或处于锁定状态`,
            '仅允许向当前可编辑且未锁定的配置字段提交变更'
          )
        }
        if (!matchesValueType(value, spec.valueType)) {
          return new PluginControlContractError(
            'UI_CONTROL_VALUE_TYPE_MISMATCH',
            spec.name,
            `字段 ${props.group}.${props.field} 输出值类型不匹配`,
            `输出值须符合声明类型 ${spec.valueType}`
          )
        }
        if (spec.validateValue && !spec.validateValue(value)) {
          return new PluginControlContractError(
            'UI_CONTROL_VALIDATION_FAILED',
            spec.name,
            `字段 ${props.group}.${props.field} 未通过自定义控件校验`,
            '输出值必须满足控件 validateValue 契约'
          )
        }
        return null
      }

      const enqueueWrite = (
        value: unknown,
        phase: 'draft' | 'commit'
      ): Promise<PluginUiSaveResult> => {
        const write = resolvePanelWriter()
        const violation = validateWrite(value)
        if (violation) {
          return Promise.resolve(rejectViolation(violation))
        }
        // 同步记住最新有效草稿值，确保紧随其后的无参 commit 绝不会回发旧值；
        // 用单调递增的 draftSeq 标识本次写入，避免 Vue ref 对数组/对象做 Proxy 包装导致引用比较失效。
        const capturedDraftSeq = ++draftSeq
        latestDraftValue.value = value
        hasPendingDraft.value = true
        const capturedEpoch = queueEpoch
        const capturedPanel = props.panel
        const capturedActivationId = props.panel.mount?.activationId
        const capturedConfigUid = props.panel.target?.configUid
        const capturedGroup = props.group
        const capturedField = props.field

        const run = async (): Promise<PluginUiSaveResult> => {
          const isStale =
            !isMounted ||
            queueEpoch !== capturedEpoch ||
            props.panel !== capturedPanel ||
            props.panel.mount?.activationId !== capturedActivationId ||
            props.panel.target?.configUid !== capturedConfigUid ||
            props.group !== capturedGroup ||
            props.field !== capturedField
          if (isStale) {
            const discarded: PluginUiSaveResult = {
              ok: false,
              code: 'stale_write_discarded',
              message: '配置已刷新或控件上下文已变更，已丢弃过期写入',
            }
            emit('saved', discarded)
            return discarded
          }
          // 真正写入前重验：防止排队等待期间字段变只读、面板被锁定或禁用。
          const rechecked = validateWrite(value)
          if (rechecked) {
            if (queueEpoch === capturedEpoch && draftSeq === capturedDraftSeq) {
              hasPendingDraft.value = false
            }
            return rejectViolation(rechecked)
          }
          const revision = capturedPanel.configRevision.value
          if (phase === 'commit') possibleReadback = revision + 1
          let result: PluginUiSaveResult | undefined
          try {
            result = await write([{ group: capturedGroup, field: capturedField, value }], phase)
          } finally {
            possibleReadback = undefined
            const currentRevision = capturedPanel.configRevision.value
            if (
              queueEpoch === capturedEpoch &&
              currentRevision !== revision &&
              !(
                result?.ok &&
                result.readbackRevision === revision + 1 &&
                result.readbackRevision === currentRevision
              )
            ) {
              invalidateQueue()
            }
          }
          if (
            queueEpoch === capturedEpoch &&
            phase === 'commit' &&
            result.ok &&
            draftSeq === capturedDraftSeq
          ) {
            hasPendingDraft.value = false
          }
          emit('saved', result)
          return result
        }
        return enqueue(run)
      }

      return () => {
        resolvePanelWriter()
        resolveDeclaredHint()
        return h(
          'div',
          {
            class: 'mas-plugin-custom-control',
            'data-mas-plugin-control': spec.name,
          },
          [
            h(spec.component, {
              ...props.controlProps,
              modelValue: effectiveValue.value,
              disabled: effectiveDisabled.value,
              getPopupContainer: resolvePluginPopupContainer,
              listHeight: DEFAULT_DROPDOWN_LIST_HEIGHT,
              'onUpdate:modelValue': (value: unknown) => {
                void enqueueWrite(value, 'draft')
              },
              onCommit: (value: unknown) => {
                const commitValue = value !== undefined ? value : effectiveValue.value
                void enqueueWrite(commitValue, 'commit')
              },
            }),
          ]
        )
      }
    },
  })
}

export { DeclarativeControl }
