import { OpenAPI, type FrontendSurfaceMount } from '@/api'
import { request } from '@/api/core/request'

export type PluginUiActivation = Pick<
  FrontendSurfaceMount,
  'pluginName' | 'activationId' | 'pageId'
>

export function pluginUiPost<T>(
  url: string,
  body: object,
  { pluginName, activationId, pageId }: PluginUiActivation,
  locale?: string
) {
  return request<T>(OpenAPI, {
    method: 'POST',
    url,
    body,
    query: locale ? { locale } : undefined,
    mediaType: 'application/json',
    headers: {
      'X-Plugin-Ui-Provider': pluginName,
      'X-Plugin-Ui-Activation': activationId,
      'X-Plugin-Ui-Page': pageId,
    },
  })
}
