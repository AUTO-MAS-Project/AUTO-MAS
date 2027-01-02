import { computed, type Ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { Service } from '@/api'
import { translate as t } from '@/core/i18n'
import { useShareAccount } from './useShareAccount'

export function useSharedFiles(
  page: Ref<number>,
  keyword: Ref<string>,
  category: Ref<string | undefined>,
  fileId: Ref<number | null>
) {
  const { state, authorized, refresh } = useShareAccount()
  const username = computed(() => (authorized.value ? state.value.username : ''))
  const checked = <T extends { code?: number; message?: string }>(result: T) => {
    if (result.code === 401) void refresh()
    if (result.code !== 200) throw new Error(result.message || t('core.themeStore.mine.loadFailed'))
    return result
  }

  const { data: categories } = useQuery({
    queryKey: ['data-center', 'categories'],
    enabled: authorized,
    staleTime: 300_000,
    retry: false,
    queryFn: async () =>
      checked(await Service.listShareCategoriesApiShareFilesCategoriesPost()).categories ?? {},
  })
  // 不缓存离开页面或切换账号前的私人资源与审核意见。
  const files = useQuery({
    queryKey: ['data-center', 'mine', username, page, keyword, category],
    enabled: authorized,
    gcTime: 0,
    retry: false,
    queryFn: async () =>
      checked(
        await Service.listShareFilesApiShareFilesMinePost({
          page: page.value,
          pageSize: 10,
          categoryKey: category.value ?? '',
          keyword: keyword.value,
        })
      ),
  })
  const versions = useQuery({
    queryKey: ['data-center', 'versions', username, fileId],
    enabled: computed(() => authorized.value && fileId.value !== null),
    gcTime: 0,
    retry: false,
    queryFn: async () => {
      const response = checked(
        await Service.listShareVersionsApiShareFilesVersionsPost({
          fileId: fileId.value!,
        })
      )
      return [...(response.items ?? [])].sort((a, b) => b.versionNo - a.versionNo)
    },
  })

  return { files, versions, username, categories, refresh }
}
