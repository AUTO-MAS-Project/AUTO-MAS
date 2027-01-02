import { isAxiosError } from 'axios'
import { ApiError, Service } from '@/api'
import { t, type AppLocale } from '@/core/i18n'
import { getApiErrorMessage } from '@/core/api/apiError'

/** 只通过生成客户端读取资源；语言偏好由 Electron 保存。 */
export function useBackendI18nApi() {
  async function request<T>(
    fetchResource: () => Promise<{ code?: number; message?: string; data: T }>,
    canRetry: () => boolean
  ): Promise<T> {
    for (let attempt = 0; ; attempt++) {
      try {
        const response = await fetchResource()
        if (response.code !== 200) throw new Error(response.message)
        return response.data
      } catch (error) {
        const temporary =
          error instanceof ApiError
            ? [408, 429, 500, 502, 503, 504].includes(error.status)
            : isAxiosError(error) &&
              ['ERR_NETWORK', 'ETIMEDOUT', 'ECONNABORTED'].includes(error.code ?? '')
        if (attempt === 0 && temporary && canRetry()) {
          await new Promise(resolve => setTimeout(resolve, 500))
          if (canRetry()) continue
        }
        throw new Error(getApiErrorMessage(error, t('bootstrap.i18n.unavailable')))
      }
    }
  }

  return {
    getLocales: (canRetry: () => boolean) =>
      request(() => Service.getLocalesApiI18NLocalesGet(), canRetry),
    getMessages: (locale: AppLocale, canRetry: () => boolean) =>
      request(() => Service.getMessagesApiI18NMessagesGet(locale), canRetry),
  }
}
