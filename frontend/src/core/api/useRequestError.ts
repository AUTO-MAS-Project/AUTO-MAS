import { ref } from 'vue'
import { message } from 'ant-design-vue'
import { getApiErrorMessage } from './apiError'

/** 保留本次失败供页面读取；页面自行呈现错误时可以关闭弹窗。 */
export function useRequestError() {
  const error = ref<string | null>(null)

  function reportError(cause: unknown, fallback: string, notify = true) {
    const text = getApiErrorMessage(cause, fallback)
    error.value = text
    if (notify) message.error(text)
  }

  return { error, reportError }
}
