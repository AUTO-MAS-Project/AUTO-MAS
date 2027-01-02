import { computed, toValue, type InjectionKey, type MaybeRefOrGetter } from 'vue'
import { useI18n } from 'vue-i18n'
import { useMutation, useQueryClient } from '@tanstack/vue-query'
import { useConfigQuery } from '@/core/config/configUiSync'
import { Service } from '@/api'
import { useGamesApi, checkedGameResponse, useGameBindingQuery } from '@/core/games/useGamesApi'
import { useScriptApi } from '@/core/scripts/useScriptApi'
import { useUserApi } from '@/core/scripts/useUserApi'
import { useSaveQueue } from '@/core/config/useSaveQueue'
import { useScriptConfigLock } from '@/core/scripts/useScriptConfigLock'
import { gameDevices, visibleDevices, type GameBindingValue } from '@/core/games/games'

export interface GameBindingDraft {
  readonly value: GameBindingValue
  readonly supported: boolean
  readonly disabled: boolean
  readonly deviceDisabled: boolean
  update(value: GameBindingValue): void
}

export const gameBindingDraftKey: InjectionKey<GameBindingDraft> = Symbol('gameBindingDraft')

/** 编辑页使用宿主草稿，控制页和未迁移的面板继续即时保存。 */
export function useGameBinding(options: {
  scriptId: MaybeRefOrGetter<string>
  /** 账号页传账号 ID；托管本体不传 */
  userId?: MaybeRefOrGetter<string | undefined>
  enabled?: MaybeRefOrGetter<boolean>
  draft?: GameBindingDraft
}) {
  const { t } = useI18n()
  const client = useQueryClient()
  const games = useGamesApi()
  const { updateScript } = useScriptApi()
  const { updateUser } = useUserApi()
  const scriptId = computed(() => toValue(options.scriptId))
  const userId = computed(() => toValue(options.userId))
  const enabled = computed(() => toValue(options.enabled) ?? true)
  const { configLocked } = useScriptConfigLock(() =>
    userId.value ? { scriptId: scriptId.value, userId: userId.value } : scriptId.value
  )
  const { draft } = options
  const queryKey = computed(() => ['game-binding', scriptId.value, userId.value])
  // 编辑器已经读取本页配置，账号页只需补读托管的继承目标。
  const query = useGameBindingQuery(
    scriptId,
    draft ? undefined : userId,
    () => enabled.value && (!draft || !!userId.value)
  )
  const loading = computed(() => !draft && query.isPending.value)
  const binding = computed<GameBindingValue>(() => {
    if (draft) return draft.value
    const value = save.isPending.value ? save.variables.value : query.data.value?.binding
    return {
      game_id: value?.game_id ?? '-',
      device_id: value?.device_id ?? '-',
      unavailable_reason: value?.unavailable_reason,
    }
  })
  const bindingOptions = useConfigQuery({
    queryKey: computed(() => ['game-binding-options', scriptId.value, userId.value]),
    enabled: computed(() => enabled.value && !!scriptId.value),
    queryFn: async () =>
      checkedGameResponse(
        await Service.gameBindingOptionsApiGamesBindingOptionsPost({
          scriptId: scriptId.value,
          userId: userId.value,
        })
      ),
  })
  const targetOptions = computed(() =>
    (bindingOptions.data.value?.data ?? []).map(option => ({
      ...option,
      label:
        option.value === '@parent'
          ? t('core.games.inheritHint', { name: inheritedName.value })
          : option.label,
    }))
  )
  // 编辑器的能力声明与当前草稿同源，选项缓存只负责提供候选。
  const bindingSupported = computed(
    () =>
      draft?.supported ??
      (bindingOptions.data.value?.supported !== false &&
        (!userId.value || bindingOptions.data.value?.accountOverrideSupported !== false))
  )
  const hasBinding = computed(
    () => binding.value.game_id !== '-' || !!binding.value.unavailable_reason
  )
  const selectedOptionWarning = computed(
    () =>
      bindingOptions.data.value?.data?.find(option => option.value === binding.value.game_id)
        ?.warning ?? ''
  )
  const selected = computed(() => games.rows.value.find(game => game.uid === binding.value.game_id))
  const devices = computed(() => (selected.value ? gameDevices(selected.value) : []))
  // 设备下拉：所绑设备已删除时仍列出（禁用并标「已删除」），不露出 uid
  const deviceOptions = computed(() =>
    visibleDevices(selected.value, binding.value.device_id).map(device => {
      const name = device.document?.info?.name ?? ''
      const deleted = t('core.games.deleted')
      return {
        value: device.uid,
        label: device.deleted ? (name ? `${name} (${deleted})` : deleted) : name,
        disabled: device.deleted,
      }
    })
  )
  // 删除实例时托管正在运行，收尾或下次启动规整之前绑定仍指向墓碑
  const deviceMissing = computed(
    () =>
      binding.value.device_id !== '-' &&
      !!selected.value &&
      !devices.value.some(device => device.uid === binding.value.device_id)
  )
  const bindingProblem = computed(
    () =>
      binding.value.unavailable_reason ||
      (!bindingSupported.value && hasBinding.value ? t('core.games.bindingUnsupported') : '') ||
      (deviceMissing.value ? t('core.games.deviceDeleted') : '')
  )
  const bindingWarning = computed(() => bindingProblem.value || selectedOptionWarning.value)
  const inheritedName = computed(
    () =>
      games.rows.value.find(game => game.uid === query.data.value?.inherited?.game_id)?.document
        .info?.name ?? t('core.games.noTarget')
  )
  const userSaveQueue = useSaveQueue()
  const save = useMutation({
    mutationKey: computed(() => ['game-binding-save', scriptId.value, userId.value]),
    scope: { id: `script-save:${scriptId.value}` },
    retry: false,
    mutationFn: async (value: GameBindingValue) => {
      const currentUserId = userId.value
      const ok = currentUserId
        ? await userSaveQueue.enqueue(
            () => updateUser(scriptId.value, currentUserId, { game: value }),
            'game'
          )
        : await updateScript(scriptId.value, { game: value })
      if (!ok) throw new Error(t('core.games.saveFailed'))
    },
    onSettled: () => client.invalidateQueries({ queryKey: queryKey.value }),
  })
  const saving = save.isPending
  const controlsDisabled = computed(
    () => configLocked.value || saving.value || loading.value || !!draft?.disabled
  )
  const error = computed(() => query.error.value ?? bindingOptions.error.value ?? save.error.value)

  async function change(value: GameBindingValue) {
    if (draft) return draft.update(value)
    await save.mutateAsync(value).catch(() => {})
  }

  function resetBinding() {
    return change({ game_id: '-', device_id: '-' })
  }

  function selectTarget(value: unknown) {
    if (typeof value === 'string') return change({ game_id: value, device_id: '-' })
  }

  function selectDevice(value: unknown) {
    if (typeof value === 'string')
      return change({ game_id: binding.value.game_id, device_id: value })
  }

  function reload() {
    if (!draft || userId.value) void query.refetch()
    void bindingOptions.refetch()
    void games.refresh()
  }

  return {
    games,
    binding,
    loading,
    options: bindingOptions,
    targetOptions,
    bindingSupported,
    hasBinding,
    selectedOptionWarning,
    bindingProblem,
    bindingWarning,
    selected,
    devices,
    deviceOptions,
    deviceMissing,
    inheritedName,
    saving,
    controlsDisabled,
    error,
    resetBinding,
    selectTarget,
    selectDevice,
    reload,
  }
}

export type GameBindingState = ReturnType<typeof useGameBinding>
