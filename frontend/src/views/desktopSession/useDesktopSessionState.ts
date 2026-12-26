import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { isRemoteWeb } from '@/utils/environment'
import type { ChildSessionState } from '../../../electron/services/localRdpProtocol'
import type { DesktopSessionRequest } from '../../../electron/services/desktopSessionProtocol'

export function useDesktopSessionState(active: () => boolean) {
  const { t } = useI18n()
  const text = (key: string) => t('bootstrap.desktopSession.' + key)
  const api = window.electronAPI
  const supported = ref<boolean>()
  const state = ref<ChildSessionState>()
  const pending = ref<'toggle' | 'open' | 'logout'>()
  const enabled = computed(() => state.value?.enabled)
  const status = computed(() => {
    const snapshot = state.value
    if (!snapshot) return 'unknown'
    if (snapshot.session !== 'none') return snapshot.session
    return snapshot.enabled ? 'enabled' : 'disabled'
  })
  const existing = computed(() => status.value === 'unmanaged' || status.value === 'connected')
  const openLabel = computed(() => {
    if (status.value === 'connected') return 'childSwitch.show'
    if (status.value === 'unmanaged') return 'childSwitch.takeover'
    return status.value === 'enabled' ? 'open' : undefined
  })
  const locked = computed(
    () => !active() || supported.value !== true || !!pending.value || status.value === 'busy'
  )

  let reading = false
  let revision = 0
  async function refresh() {
    if (!active() || isRemoteWeb || reading || pending.value || supported.value === false) return
    const version = ++revision
    reading = true
    try {
      supported.value ??= (await api?.desktopSessionSupported?.()) === true
      if (!supported.value) return
      const snapshot = await api.localRdp?.('childState')
      if (revision === version) state.value = snapshot
    } catch {
      if (revision === version) state.value = undefined
    } finally {
      if (revision === version) reading = false
    }
  }

  // 仅在设置页可见时轮询。开始操作后丢弃此前返回的快照。
  watch(
    active,
    (visible, _, onCleanup) => {
      if (!visible || isRemoteWeb) return
      void refresh()
      const timer = setInterval(refresh, 4000)
      onCleanup(() => {
        clearInterval(timer)
        revision++
        reading = false
      })
    },
    { immediate: true }
  )
  onMounted(() => window.addEventListener('focus', refresh))
  onBeforeUnmount(() => window.removeEventListener('focus', refresh))

  async function run(action: 'toggle' | 'open' | 'logout', work: () => Promise<void>) {
    if (locked.value) return
    pending.value = action
    revision++
    try {
      await work()
    } catch (error) {
      const code = String(error).match(/([a-z][a-z0-9_]+)$/)?.[1]
      if (code === 'local_session_mode_busy' || code === 'session_app_transition') {
        message.error(text('errors.busy'))
      } else if (action === 'toggle') {
        message.error(text(code?.endsWith('_denied') ? 'childSwitch.denied' : 'childSwitch.failed'))
      } else {
        message.error(text(action === 'open' ? 'openFailed' : 'closeFailed'))
      }
    } finally {
      reading = false
      pending.value = undefined
      await refresh()
    }
  }

  function toggle() {
    if (!state.value) return refresh()
    return run('toggle', async () => {
      const expectedMode = 'desktop-session'
      const target = !enabled.value
      if (!target && existing.value) {
        // 关闭预览、取消、注销失败都不等于 Windows 已确认注销。
        const outcome = await api.desktopSessionLogout?.('disable')
        if (outcome === 'in-use') message.error(text('childSwitch.inUse'))
        if (outcome === 'blocked') message.error(text('errors.busy'))
        if (outcome !== 'logged-off') return
      }
      const verified = target
        ? (await api.localRdp?.('enableChild', { expectedMode }))?.enabled
        : (await api.localRdp?.('disableChildForSwitch', { expectedMode }))?.disabled
      if (!verified) throw new Error('session_mode_unknown')
    })
  }

  function logout() {
    if (!existing.value) return
    return run('logout', async () => {
      const outcome = await api.desktopSessionLogout?.()
      if (outcome === 'idle') message.info(text('idle'))
      if (outcome === 'blocked') message.error(text('errors.busy'))
    })
  }

  function open(resolution: DesktopSessionRequest['resolution']) {
    if (!openLabel.value) return
    // 同一入口复用宿主接管确认和登录流程，设置页不派发任务。
    return run('open', async () => {
      await api.desktopSessionOpen?.({ queueIds: [], resolution })
    })
  }

  return { supported, enabled, status, existing, openLabel, pending, locked, toggle, logout, open }
}
