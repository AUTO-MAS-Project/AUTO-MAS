import { computed, onMounted, onScopeDispose, ref } from 'vue'
import { message } from 'ant-design-vue'
import { translate as t } from '@/core/i18n'
import { openExternalUrl } from '@/core/runtime/openExternal'
import { IDLE_SHARE_AUTH, useShareApi, type ShareAuthState } from './useShareApi'

// 所有入口观察同一份本机授权状态。只有后端用设备码请求数据中心。
const api = useShareApi()
const state = ref<ShareAuthState>({ ...IDLE_SHARE_AUTH })
const starting = ref(false)
const authorized = computed(() => state.value.status === 'authorized')
const pending = computed(() => state.value.status === 'pending')
const accountName = computed(() => state.value.displayName || state.value.username)
let readers = 0
let revision = 0
let timer: ReturnType<typeof setTimeout> | undefined
let reading: Promise<void> | undefined

function schedule(retry = false) {
  clearTimeout(timer)
  if (!readers || (!retry && !pending.value && !authorized.value)) return
  const seconds = retry
    ? 5
    : pending.value
      ? Math.min(state.value.interval, 3)
      : Math.min(30, Math.max(1, state.value.expiresIn - 30))
  timer = setTimeout(refresh, Math.max(1, seconds) * 1000)
}

function apply(next: ShareAuthState) {
  const signedIn = pending.value && next.status === 'authorized'
  state.value = next
  schedule()
  if (signedIn)
    message.success(t('core.dataCenter.account.authorized', { name: accountName.value }))
}

function refresh(): Promise<void> {
  if (starting.value) return Promise.resolve()
  if (reading) return reading
  const ticket = revision
  const request = api
    .getShareAuthStatus()
    .then(next => {
      if (ticket !== revision) return
      if (next) apply(next)
      else schedule(true)
    })
    .finally(() => {
      if (reading === request) reading = undefined
    })
  reading = request
  return request
}

function openVerificationPage() {
  const uri = state.value.verificationUri
  if (/^https?:\/\//i.test(uri)) openExternalUrl(uri)
  else message.error(t('core.dataCenter.account.startFailed'))
}

async function change(action: 'login' | 'cancel' | 'logout' | 'switch') {
  if (starting.value) return
  starting.value = true
  revision++
  reading = undefined
  clearTimeout(timer)
  try {
    if (action === 'switch' || action === 'logout') {
      const next = await api.logoutShareAuth()
      if (!next) throw new Error(api.error.value || t('core.dataCenter.account.startFailed'))
      apply(next)
      if (action === 'logout') return
    }
    const next = await (action === 'cancel' ? api.cancelShareAuth() : api.startShareAuth())
    if (!next) throw new Error(api.error.value || t('core.dataCenter.account.startFailed'))
    apply(next)
    if (action !== 'cancel' && pending.value) openVerificationPage()
  } catch (error) {
    message.error(error instanceof Error ? error.message : t('core.dataCenter.account.startFailed'))
    schedule(true)
  } finally {
    starting.value = false
  }
}

const account = {
  state,
  starting,
  authorized,
  pending,
  accountName,
  refresh,
  openVerificationPage,
  login: () => change('login'),
  cancel: () => change('cancel'),
  logout: () => change('logout'),
  switchAccount: () => change('switch'),
}

export function useShareAccount() {
  let mounted = false
  onMounted(() => {
    mounted = true
    readers++
    if (readers === 1) window.addEventListener('focus', refresh)
    void refresh()
  })
  onScopeDispose(() => {
    if (!mounted || --readers) return
    window.removeEventListener('focus', refresh)
    clearTimeout(timer)
  })
  return account
}

export type ShareAccount = typeof account
