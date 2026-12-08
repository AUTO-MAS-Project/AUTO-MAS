<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import DesktopAccountPicker from './components/DesktopAccountPicker.vue'
import DesktopSessionPasswordDialog from './components/DesktopSessionPasswordDialog.vue'
import { finishDesktopLogin, pendingDesktopLogin } from '@/composables/useDesktopSessionLogin'
import { BlockOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import type { GlobalConfig } from '@/api'
import SectionCard from '@/components/ui/SectionCard.vue'
import SettingRow from '@/components/ui/SettingRow.vue'
import { getConfig, saveConfig } from '@/utils/config'
import type { SettingGroupChangeHandler } from '@/views/setting/settingTypes'
import { useDesktopSessionTargets, type DesktopSessionLaunchMode } from './useDesktopSessionTargets'
import type { DesktopSessionRequest } from '../../../electron/services/desktopSessionProtocol'

/**
 * 设置 → 功能里的桌面分身卡片：集中管理在分身里跑的队列和托管。
 * 两份清单存在后端 GlobalConfig.DesktopSession，读写走设置页的保存链路：
 * Targets 是单独启动时进分身的托管，StartOnOpen 是「打开分身并启动任务」一并派发的队列和托管；
 * 托管行用下拉选其一或两者，队列只在 StartOnOpen 里。
 * 分辨率与最小化方式只有 Electron 用，存在 frontend_config。
 */
const props = defineProps<{
  active: boolean
  settings: GlobalConfig
  handleSettingGroupChange: SettingGroupChangeHandler
}>()

const { t } = useI18n()
const text = (key: string) => t(`bootstrap.desktopSession.${key}`)

const supported = ref<boolean>()
const starting = ref<string | null>(null)
const mode = ref<DesktopSessionRequest['mode']>('proxy')
const resolution = ref<DesktopSessionRequest['resolution']>('primary')

const {
  loading: loadingTargets,
  adding,
  atLimit,
  candidates,
  rows: targetRows,
  launchIds,
  load: loadTargets,
  add: addTarget,
  setMode,
  remove: removeTarget,
} = useDesktopSessionTargets({
  settings: () => props.settings,
  save: props.handleSettingGroupChange,
  onAddRejected: issue => message.warning(text(issue)),
  onLoadFailed: () => message.error(text('loadTasksFailed')),
})

const addOptions = computed(() =>
  candidates.value.map(({ target, powerAction }) => {
    const label = `${t(`core.scheduler.scope.${target.kind}`)} · ${target.name}`
    return {
      value: target.value,
      disabled: powerAction,
      label: powerAction ? `${label} · ${text('powerAction')}` : label,
    }
  })
)

const launchModeOptions = computed(() =>
  (['startOnOpen', 'standalone', 'both'] as const).map(value => ({
    value,
    label: text(
      { startOnOpen: 'runStartOnOpen', standalone: 'runStandalone', both: 'runBoth' }[value]
    ),
  }))
)

const rows = computed(() =>
  targetRows.value.map(row => ({
    ...row,
    launchMode: (row.standalone && row.startOnOpen
      ? 'both'
      : row.standalone
        ? 'standalone'
        : 'startOnOpen') as DesktopSessionLaunchMode,
    kindLabel: row.kind ? text(row.kind === 'queue' ? 'queueLabel' : 'scriptLabel') : undefined,
    // 标签里是短语，不带句末标点（词表里这几句同时用在完整的提示句里）
    issueText: row.issue ? text(row.issue).replace(/[。.]$/, '') : undefined,
  }))
)

const loginDialog = ref(false)
const loginError = ref('')
const pendingOpenIds = ref<string[]>()
const picker = ref<{ ids: string[]; key: string }>()
let pendingScopes: DesktopSessionRequest['accountScopes']
function chooseAccounts(ids: string[], key: string) {
  picker.value = { ids: [...ids], key }
}
async function startSelection(scopes: NonNullable<DesktopSessionRequest['accountScopes']>) {
  const selection = picker.value
  if (!selection || starting.value) return
  if (await open(selection.ids, selection.key, scopes)) picker.value = undefined
}

function closeLogin() {
  loginDialog.value = false
  loginError.value = ''
  pendingOpenIds.value = undefined
  pendingScopes = undefined
  finishDesktopLogin('cancelled')
}

watch(
  [pendingDesktopLogin, () => props.active, supported],
  ([waiting, active, available]) => {
    if (!active) {
      if (loginDialog.value) closeLogin()
      return
    }
    if (!waiting) return
    if (available === false) finishDesktopLogin('failed')
    if (available) loginDialog.value = true
  },
  { immediate: true }
)
onBeforeUnmount(closeLogin)

async function submitLogin(password: string) {
  if (starting.value) return
  const openIds = pendingOpenIds.value
  starting.value = 'login'
  loginError.value = ''
  try {
    const scopes = pendingScopes
    const result = await window.electronAPI.desktopSessionConnectForTask?.({
      password,
      mode: mode.value,
      resolution: resolution.value,
      forTask: openIds === undefined,
    })
    if (!loginDialog.value) return
    if (result !== 'connected') {
      if (result === 'cancelled') closeLogin()
      else
        loginError.value = t(
          result === 'credentials_rejected'
            ? 'bootstrap.desktopSession.loginRejected'
            : result === 'login_state_save_failed'
              ? 'bootstrap.desktopSession.loginStateSaveFailed'
              : result === 'preview_unavailable'
                ? 'bootstrap.desktopSession.errors.preview_unavailable'
                : 'bootstrap.desktopSession.startFailed'
        )
      return
    }
    loginDialog.value = false
    finishDesktopLogin('connected')
    pendingOpenIds.value = undefined
    pendingScopes = undefined
    if (openIds?.length) {
      await window.electronAPI.desktopSessionOpen?.({
        queueIds: [...openIds],
        accountScopes: scopes,
        mode: mode.value,
        resolution: resolution.value,
      })
    }
  } catch {
    if (loginDialog.value) loginError.value = t('bootstrap.desktopSession.startFailed')
    else message.error(t('bootstrap.desktopSession.openFailed'))
  } finally {
    starting.value = null
  }
}

async function open(
  queueIds: string[],
  key: string,
  accountScopes?: DesktopSessionRequest['accountScopes']
) {
  const launch = window.electronAPI?.desktopSessionOpen
  if (!launch || supported.value !== true) return false
  starting.value = key
  try {
    const result = await launch({
      queueIds: [...queueIds],
      accountScopes,
      mode: mode.value,
      resolution: resolution.value,
    })
    if (result === 'setup_required' && props.active) {
      pendingScopes = accountScopes
      pendingOpenIds.value = [...queueIds]
      loginError.value = ''
      loginDialog.value = true
    }
    return true
  } catch {
    message.error(text('openFailed'))
    return false
  } finally {
    starting.value = null
  }
}

function saveConnection(patch: {
  desktopSessionMode?: DesktopSessionRequest['mode']
  desktopSessionResolution?: DesktopSessionRequest['resolution']
}) {
  // saveConfig 内部已按提交顺序串行落盘；失败时本次打开仍用界面上的值。
  void saveConfig(patch).catch(() => undefined)
}

function changeMode(value: unknown) {
  if (value !== 'proxy' && value !== 'native') return
  mode.value = value
  saveConnection({ desktopSessionMode: value })
}

function changeResolution(value: unknown) {
  if (value !== '1080p' && value !== '1440p' && value !== 'primary') return
  resolution.value = value
  saveConnection({ desktopSessionResolution: value })
}

onMounted(async () => {
  void loadTargets()
  try {
    const config = await getConfig()
    if (config.desktopSessionMode === 'native') mode.value = 'native'
    if (config.desktopSessionResolution === '1080p' || config.desktopSessionResolution === '1440p')
      resolution.value = config.desktopSessionResolution
  } catch {
    // 读不到偏好时用默认参数。
  }
  try {
    supported.value = (await window.electronAPI?.desktopSessionSupported?.()) === true
  } catch {
    supported.value = false
    message.error(text('loadTasksFailed'))
  }
})
</script>

<template>
  <SectionCard :title="text('title')" :icon="BlockOutlined">
    <a-alert type="warning" show-icon class="card-alert" :message="text('experimental')" />
    <a-alert
      v-if="supported === false"
      type="info"
      show-icon
      class="card-alert"
      :message="text('unsupported')"
    />

    <SettingRow :label="text('resolution')">
      <a-select
        :value="resolution"
        class="row-select"
        :aria-label="text('resolution')"
        :options="[
          { value: 'primary', label: text('primaryResolution') },
          { value: '1080p', label: '1920 × 1080' },
          { value: '1440p', label: '2560 × 1440' },
        ]"
        @change="changeResolution"
      />
    </SettingRow>

    <SettingRow :label="text('minimizeMode')">
      <a-select
        :value="mode"
        class="row-select"
        :aria-label="text('minimizeMode')"
        :options="[
          { value: 'proxy', label: text('proxy') },
          { value: 'native', label: text('native') },
        ]"
        @change="changeMode"
      />
    </SettingRow>

    <SettingRow stacked :label="text('startTasks')">
      <div class="targets">
        <a-select
          :value="null"
          show-search
          class="add-select"
          option-filter-prop="label"
          :options="addOptions"
          :loading="loadingTargets || adding"
          :disabled="atLimit || adding"
          :placeholder="text('selectTasks')"
          :aria-label="text('selectTasks')"
          @dropdown-visible-change="
            (visible: boolean) => visible && !loadingTargets && loadTargets()
          "
          @select="addTarget"
        />
        <a-list v-if="rows.length" size="small" bordered :data-source="rows" class="target-list">
          <template #renderItem="{ item }">
            <a-list-item>
              <template #actions>
                <a-select
                  v-if="item.kind === 'script'"
                  size="small"
                  class="mode-select"
                  :value="item.launchMode"
                  :options="launchModeOptions"
                  :disabled="!item.known || adding"
                  :aria-label="text('launchMode')"
                  @change="(value: DesktopSessionLaunchMode) => setMode(item.id, value)"
                />
                <a-button
                  type="link"
                  size="small"
                  :disabled="supported !== true || !item.launchable"
                  :loading="starting === item.id"
                  @click="chooseAccounts([item.id], item.id)"
                >
                  {{ text('start') }}
                </a-button>
                <a-button
                  type="link"
                  size="small"
                  danger
                  :disabled="adding"
                  @click="removeTarget(item.id)"
                >
                  {{ text('removeTarget') }}
                </a-button>
              </template>
              <div class="target-main">
                <span class="target-name">
                  <a-tag v-if="item.kindLabel" class="target-kind">{{ item.kindLabel }}</a-tag>
                  <!-- 查不到名字时（已删除，或名单还没读回）不把 uid 当名字显示 -->
                  <span v-if="item.name !== item.id" class="target-label" :title="item.name">{{
                    item.name
                  }}</span>
                </span>
                <a-tag v-if="item.issueText" color="warning" class="target-issue">
                  {{ item.issueText }}
                </a-tag>
              </div>
            </a-list-item>
          </template>
        </a-list>
      </div>
    </SettingRow>

    <template #footer>
      <div class="footer-actions">
        <a-button
          :disabled="supported !== true || starting !== null"
          :loading="starting === 'open'"
          @click="open([], 'open')"
        >
          {{ text('open') }}
        </a-button>
        <a-button
          type="primary"
          :disabled="supported !== true || starting !== null || !launchIds.length"
          :loading="starting === 'all'"
          @click="chooseAccounts(launchIds, 'all')"
        >
          {{ text('openWithTasks') }}
        </a-button>
      </div>
    </template>
    <DesktopAccountPicker
      v-if="picker"
      :ids="picker.ids"
      :submitting="starting !== null"
      @cancel="picker = undefined"
      @start="startSelection"
    />
    <DesktopSessionPasswordDialog
      v-model:open="loginDialog"
      first-login
      :submitting="starting === 'login'"
      @submit="submitLogin"
      @cancel="closeLogin"
    >
      <a-typography-text>{{ t('bootstrap.desktopSession.firstLoginHint') }}</a-typography-text>
      <a-alert v-if="loginError" type="error" show-icon :message="loginError" />
    </DesktopSessionPasswordDialog>
  </SectionCard>
</template>

<style scoped>
.card-alert {
  margin-bottom: 8px;
}

.row-select,
.add-select,
.targets {
  width: 100%;
}

.targets {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.target-list :deep(.ant-list-item) {
  gap: 8px;
}

.target-list :deep(.ant-list-item-action) {
  flex: 0 0 auto;
  margin-inline-start: 0;
}

.mode-select {
  width: 112px;
}

.target-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  min-width: 0;
}

.target-name {
  display: flex;
  align-items: center;
  max-width: 100%;
  min-width: 0;
}

.target-kind {
  flex: 0 0 auto;
}

.target-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.target-issue {
  max-width: 100%;
  margin-inline-end: 0;
  white-space: normal;
}

.footer-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  margin-inline-start: auto;
}
</style>
