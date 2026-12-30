import { computed, h, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNavigateTo } from '@/core/navigation/navigateTo'
import { message } from 'ant-design-vue'
import { openConfirm } from '@/shared/composables/useConfirm'
import { apiErrorMessage } from '@/core/api/apiResult'
import {
  LIFECYCLE_LABEL_KEYS,
  actionEditable,
  actionVisible,
  lifecycleAffected,
  lifecycleCascade,
  lifecycleCascadeUsage,
  lifecycleDecision,
  type DisableScope,
  type InstalledPluginView,
  type LifecycleAction,
  type LifecycleDecision,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'

export type GuardedAction = 'disable' | 'uninstall'

interface LifecycleGuard {
  uid: string
  action: GuardedAction
}

const CONFIRM_TITLE_KEYS: Record<GuardedAction, string> = {
  disable: 'core.plugins.disableConfirmTitle',
  uninstall: 'core.plugins.uninstallConfirmTitle',
}

const isBlocked = (decision: LifecycleDecision) =>
  decision.kind === 'blockedInUse' ||
  decision.kind === 'blockedCascade' ||
  decision.kind === 'blockedUnknown'

/**
 * 已安装页签的操作编排：启用、重载直接提交；停用、卸载先按 lifecycleDecision 拦截或确认。
 * 能对上托管类型的插件、会连带停用下游专项的插件在判断前先重取一次用量。
 * 拦截弹层打开期间，用量重新读到后若已不再拦截，就关掉弹层接着走确认或直接执行。
 */
export function useInstalledActions() {
  const navigateTo = useNavigateTo()
  const { t } = useI18n()
  const { data, installation, lock, runLifecycle, runLifecycleBatch, batch } = usePluginCenter()
  const guard = ref<LifecycleGuard | null>(null)

  /** 本插件及连带范围里各专项的用量一起判断。 */
  const decide = (view: InstalledPluginView, action: GuardedAction) =>
    lifecycleDecision(
      action,
      view,
      data.usageOf(view),
      lifecycleCascadeUsage(action, view, data.installed.value, data.usageOf)
    )

  const guardView = computed(
    () => (guard.value && data.installed.value.find(view => view.uid === guard.value?.uid)) || null
  )
  const guardDecision = computed<LifecycleDecision | null>(() =>
    guard.value && guardView.value ? decide(guardView.value, guard.value.action) : null
  )

  /** 确认文案后面列出本插件及连带范围里各专项名下会一并删除的托管与计划表。 */
  const confirmContent = (
    view: InstalledPluginView,
    action: GuardedAction,
    scopes: DisableScope[]
  ) => {
    const text =
      action === 'uninstall'
        ? t('core.plugins.uninstallConfirmContent', { name: view.name })
        : t('core.plugins.disableConfirmContent', {
            name: view.name,
            scopes: scopes.map(scope => t(`core.plugins.disableScope.${scope}`)).join(' / '),
          })
    const { scripts, plans } = lifecycleAffected(action, view, data.installed.value, data.usageOf)
    if (!scripts.length && !plans) return text
    const items = [
      ...scripts,
      ...(plans ? [t('core.plugins.disableAffectedPlans', { count: plans })] : []),
    ]
    // openConfirm 的 description 只收字符串或 VNode：每次打开确认框现建一份。
    return h('div', [
      h('p', text),
      h('div', t('core.plugins.disableAffected')),
      h(
        'ul',
        { style: 'margin: 4px 0 0; padding-left: 20px' },
        items.map(item => h('li', item))
      ),
    ])
  }

  const confirm = (view: InstalledPluginView, action: GuardedAction, scopes: DisableScope[]) =>
    // 沿用原有确认文案：卸载始终提示删除配置，停用列出后端给的影响范围；两者都列出连带删除的托管、计划表。
    openConfirm({
      tone: 'danger',
      title: t(CONFIRM_TITLE_KEYS[action]),
      description: confirmContent(view, action, scopes),
      okText: t(LIFECYCLE_LABEL_KEYS[action]),
      cancelText: t('core.common.cancel'),
    })

  const proceed = async (
    view: InstalledPluginView,
    action: GuardedAction,
    decision: LifecycleDecision
  ): Promise<boolean> => {
    if (isBlocked(decision)) {
      guard.value = { uid: view.uid, action }
      return false
    }
    if (action === 'uninstall') {
      let canBatch = false
      try {
        canBatch = await batch.enabled()
      } catch {
        return false
      }
      if (canBatch) {
        if (!view.pluginId || view.drift === 'package_removed') return false
        if (!lock.acquire({ uid: view.uid, action })) return false
        try {
          const result = await batch.runDirect({ installs: [], uninstalls: [view.pluginId] })
          const succeeded = result.phase === 'done'
          if (succeeded) {
            message.success(t('core.plugins.state.unloaded'))
            await data.reload()
          } else if (result.phase === 'rolled_back') {
            message.error(t('bootstrap.pluginBatch.rolledBack'))
          } else if (result.phase === 'failed' && !result.report) {
            message.error(result.message || t('core.plugins.actionFailed'))
          }
          return succeeded
        } finally {
          lock.release()
        }
      }
    }
    if (action === 'uninstall') return false
    if (decision.kind === 'confirm' && !(await confirm(view, action, decision.scopes))) return false
    return runLifecycle(view, action)
  }

  const request = async (view: InstalledPluginView, action: LifecycleAction): Promise<boolean> => {
    if (view.drift === 'package_removed') {
      const confirmed = await openConfirm({
        title: t('bootstrap.failure.missing'),
        description: t('bootstrap.failure.missingNext'),
        okText: t('bootstrap.failure.market'),
        cancelText: t('core.common.cancel'),
      })
      if (confirmed) await navigateTo('/plugins/market')
      return false
    }
    if (action === 'enable' || action === 'reload') return runLifecycle(view, action)
    let target = view
    // 连带停用或卸载下游专项时，确认框要列出它们名下的托管，同样先重取一次用量。
    const cascades = lifecycleCascade(action, view).length > 0
    if (view.binding || cascades) {
      // 用量是进页时取的快照，托管可能已在别处新建：判断前重取一次。
      // 重取期间占用全局锁（该行显示进行中、按钮置灰，不能重复点）；失败时按「读取失败」分支拦住。
      if (!lock.acquire({ uid: view.uid, action })) return false
      try {
        await data.reloadUsage()
      } finally {
        lock.release()
      }
      const latest = data.installed.value.find(item => item.uid === view.uid)
      if (!latest) return false
      target = latest
    }
    return proceed(target, action, decide(target, action))
  }

  const batchConfirmContent = (action: GuardedAction, views: readonly InstalledPluginView[]) =>
    h('div', [
      h(
        'p',
        t(
          action === 'uninstall'
            ? 'core.plugins.batch.uninstallContent'
            : 'core.plugins.batch.disableContent'
        )
      ),
      h(
        'ul',
        { style: 'margin: 4px 0 0; padding-left: 20px' },
        views.map(view => h('li', view.name))
      ),
    ])

  const reloadUsageIfNeeded = async (
    views: readonly InstalledPluginView[],
    action: GuardedAction
  ): Promise<InstalledPluginView[] | null> => {
    const needsUsage = views.some(
      view => view.binding !== null || lifecycleCascade(action, view).length > 0
    )
    if (!needsUsage) return [...views]
    if (!lock.acquire({ uid: views[0].uid, action })) return null
    try {
      await data.reloadUsage()
    } finally {
      lock.release()
    }
    return views.flatMap(view => data.installed.value.find(item => item.uid === view.uid) ?? [])
  }

  const batchEnable = async (views: readonly InstalledPluginView[]): Promise<boolean> => {
    const targets = views.filter(
      view => actionVisible(view, 'enable') && actionEditable(view, 'enable')
    )
    if (!targets.length) return false
    const result = await runLifecycleBatch(targets, 'enable')
    if (result.failed === 0) {
      message.success(t('core.plugins.batch.enableDone', { count: result.succeeded }))
      return true
    }
    if (result.succeeded > 0) {
      message.warning(
        t('core.plugins.batch.partial', {
          succeeded: result.succeeded,
          failed: result.failed,
        })
      )
    } else {
      message.error(apiErrorMessage(result.error, t('core.plugins.batch.failed')))
    }
    return false
  }

  const batchDisable = async (views: readonly InstalledPluginView[]): Promise<boolean> => {
    const initial = views.filter(
      view => actionVisible(view, 'disable') && actionEditable(view, 'disable')
    )
    if (!initial.length) return false
    const latest = await reloadUsageIfNeeded(initial, 'disable')
    if (!latest?.length) return false
    const blocked = latest.find(view => isBlocked(decide(view, 'disable')))
    if (blocked) {
      message.warning(t('core.plugins.batch.blocked', { name: blocked.name }))
      return false
    }
    const needsConfirm = latest.some(view => decide(view, 'disable').kind === 'confirm')
    if (
      needsConfirm &&
      !(await openConfirm({
        tone: 'danger',
        title: t('core.plugins.batch.disableTitle', { count: latest.length }),
        description: batchConfirmContent('disable', latest),
        okText: t('core.plugins.disable'),
        cancelText: t('core.common.cancel'),
      }))
    )
      return false
    const result = await runLifecycleBatch(latest, 'disable')
    if (result.failed === 0) {
      message.success(t('core.plugins.batch.disableDone', { count: result.succeeded }))
      return true
    }
    if (result.succeeded > 0) {
      message.warning(
        t('core.plugins.batch.partial', {
          succeeded: result.succeeded,
          failed: result.failed,
        })
      )
    } else {
      message.error(apiErrorMessage(result.error, t('core.plugins.batch.failed')))
    }
    return false
  }

  const batchUninstall = async (views: readonly InstalledPluginView[]): Promise<boolean> => {
    const initial = views.filter(
      view =>
        !view.core &&
        view.pluginId !== null &&
        view.drift !== 'package_removed' &&
        actionVisible(view, 'uninstall') &&
        actionEditable(view, 'uninstall')
    )
    if (!initial.length) return false
    const latest = await reloadUsageIfNeeded(initial, 'uninstall')
    if (!latest?.length) return false
    const blocked = latest.find(view => isBlocked(decide(view, 'uninstall')))
    if (blocked) {
      message.warning(t('core.plugins.batch.blocked', { name: blocked.name }))
      return false
    }
    if (
      !(await openConfirm({
        tone: 'danger',
        title: t('core.plugins.batch.uninstallTitle', { count: latest.length }),
        description: batchConfirmContent('uninstall', latest),
        okText: t('core.plugins.uninstall'),
        cancelText: t('core.common.cancel'),
      }))
    )
      return false

    let canBatch = false
    try {
      canBatch = await batch.enabled()
    } catch {
      return false
    }
    if (canBatch) {
      const pluginIds = latest.flatMap(view => (view.pluginId ? [view.pluginId] : []))
      if (!pluginIds.length || !lock.acquire({ uid: latest[0].uid, action: 'uninstall' }))
        return false
      try {
        const result = await batch.runDirect({ installs: [], uninstalls: pluginIds })
        if (result.phase === 'done') {
          message.success(t('core.plugins.batch.uninstallDone', { count: latest.length }))
          await data.reload()
          return true
        }
        if (result.phase === 'rolled_back') message.error(t('bootstrap.pluginBatch.rolledBack'))
        else if (result.phase === 'failed' && !result.report)
          message.error(result.message || t('core.plugins.actionFailed'))
        return false
      } finally {
        lock.release()
      }
    }

    return false
  }

  const upgrade = (view: InstalledPluginView): Promise<boolean> =>
    view.upgrade ? installation.install(view.upgrade.document) : Promise.resolve(false)

  watch(guardDecision, decision => {
    const current = guard.value
    if (!current) return
    const view = guardView.value
    if (!view || !decision) {
      // 插件已不在列表里（例如被别处卸载），弹层没有对象可说。
      guard.value = null
      return
    }
    if (isBlocked(decision)) return
    guard.value = null
    void proceed(view, current.action, decision)
  })

  return {
    guardAction: computed(() => guard.value?.action ?? null),
    guardView,
    guardDecision,
    closeGuard: () => (guard.value = null),
    retryUsage: () => data.reloadUsage(),
    request,
    upgrade,
    batchEnable,
    batchDisable,
    batchUninstall,
  }
}
