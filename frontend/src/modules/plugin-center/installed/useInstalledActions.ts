import { computed, h, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNavigateTo } from '@/core/navigation/navigateTo'
import { openConfirm } from '@/shared/composables/useConfirm'
import {
  actionEditable,
  LIFECYCLE_LABEL_KEYS,
  lifecycleAffected,
  lifecycleCascadeUsage,
  lifecycleDecision,
  type DisableScope,
  type InstalledPluginView,
  type LifecycleAction,
  type LifecycleDecision,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'

const isBlocked = (decision: LifecycleDecision) =>
  decision.kind === 'blockedInUse' ||
  decision.kind === 'blockedCascade' ||
  decision.kind === 'blockedUnknown'

/**
 * 启用、重载直接提交，停用先核对用量，卸载交给在线批次联合求解。
 * 能对上托管类型的插件、会连带停用下游专项的插件在判断前先重取一次用量。
 * 拦截弹层打开期间，用量重新读到后若已不再拦截，就关掉弹层接着走确认或直接执行。
 */
export function useInstalledActions() {
  const navigateTo = useNavigateTo()
  const { t } = useI18n()
  const { data, installation, lock, runLifecycle, batch } = usePluginCenter()
  const guardUid = ref<string | null>(null)

  /** 本插件及连带范围里各专项的用量一起判断。 */
  const decide = (view: InstalledPluginView) =>
    lifecycleDecision(
      view,
      data.usageOf(view),
      lifecycleCascadeUsage(view, data.installed.value, data.usageOf)
    )

  const guardView = computed(
    () => (guardUid.value && data.installed.value.find(view => view.uid === guardUid.value)) || null
  )
  const guardDecision = computed<LifecycleDecision | null>(() =>
    guardView.value ? decide(guardView.value) : null
  )

  /** 确认文案后面列出本插件及连带范围里各专项名下会一并删除的托管与计划表。 */
  const confirmContent = (view: InstalledPluginView, scopes: DisableScope[]) => {
    const text = t('core.plugins.disableConfirmContent', {
      name: view.name,
      scopes: scopes.map(scope => t(`core.plugins.disableScope.${scope}`)).join(' / '),
    })
    const { scripts, plans } = lifecycleAffected(view, data.installed.value, data.usageOf)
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

  const confirm = (view: InstalledPluginView, scopes: DisableScope[]) =>
    openConfirm({
      tone: 'danger',
      title: t('core.plugins.disableConfirmTitle'),
      description: confirmContent(view, scopes),
      okText: t(LIFECYCLE_LABEL_KEYS.disable),
      cancelText: t('core.common.cancel'),
    })

  const disable = async (
    view: InstalledPluginView,
    decision: LifecycleDecision
  ): Promise<boolean> => {
    if (isBlocked(decision)) {
      guardUid.value = view.uid
      return false
    }
    if (decision.kind === 'confirm' && !(await confirm(view, decision.scopes))) return false
    return runLifecycle(view, 'disable')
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
    // 下游升级后可能已不再依赖此插件。按目标锁核对实际卸载、引用和清理范围。
    if (action === 'uninstall')
      return view.pluginId && actionEditable(view, action)
        ? batch.queueUninstall(view.pluginId)
        : false
    if (action === 'enable' || action === 'reload') return runLifecycle(view, action)
    let target = view
    // 连带停用下游专项时，确认框要列出它们名下的托管，同样先重取一次用量。
    if (view.binding || view.document.disableCascade?.length) {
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
    return disable(target, decide(target))
  }

  const upgrade = (view: InstalledPluginView): Promise<boolean> =>
    view.upgrade ? installation.install(view.upgrade.document) : Promise.resolve(false)

  watch(guardDecision, decision => {
    if (!guardUid.value) return
    const view = guardView.value
    if (!view || !decision) {
      // 插件已不在列表里（例如被别处卸载），弹层没有对象可说。
      guardUid.value = null
      return
    }
    if (isBlocked(decision)) return
    guardUid.value = null
    void disable(view, decision)
  })

  return {
    guardView,
    guardDecision,
    closeGuard: () => (guardUid.value = null),
    retryUsage: () => data.reloadUsage(),
    request,
    upgrade,
  }
}
