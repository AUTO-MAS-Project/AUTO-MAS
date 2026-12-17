<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { BlockOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import type { GlobalConfig } from '@/api'
import SectionCard from '@/components/ui/SectionCard.vue'
import SettingRow from '@/components/ui/SettingRow.vue'
import { openConfirm } from '@/composables/useConfirm'
import { getConfig, saveConfig } from '@/utils/config'
import type { SettingGroupChangeHandler } from '@/views/setting/settingTypes'
import { useDesktopSessionTargets } from './useDesktopSessionTargets'
import type { DesktopSessionRequest } from '../../../electron/services/desktopSessionProtocol'

// 本次临时启动忽略托管默认和队列项覆盖。
const props = defineProps<{
  active: boolean
  settings: GlobalConfig
  handleSettingGroupChange: SettingGroupChangeHandler
}>()

const { t } = useI18n()
const text = (key: string) => t(`bootstrap.desktopSession.${key}`)

const supported = ref<boolean>()
const starting = ref<string | null>(null)
const minimizeToTray = ref(false)
const savingTrayPreference = ref(false)
const resolution = ref<DesktopSessionRequest['resolution']>('1080p')

const {
  loading: loadingTargets,
  adding,
  atLimit,
  candidates,
  rows: targetRows,
  launchIds,
  load: loadTargets,
  add: addTarget,
  remove: removeTarget,
} = useDesktopSessionTargets({
  settings: () => props.settings,
  save: props.handleSettingGroupChange,
  onLoadFailed: () => message.error(text('loadTasksFailed')),
})

const addOptions = computed(() =>
  candidates.value.map(target => ({
    value: target.value,
    label: text(target.kind === 'queue' ? 'queueLabel' : 'scriptLabel') + ' · ' + target.name,
  }))
)

const rows = computed(() =>
  targetRows.value.map(row => ({
    ...row,
    kindLabel: row.kind ? text(row.kind === 'queue' ? 'queueLabel' : 'scriptLabel') : undefined,
    // 标签里是短语，不带句末标点（词表里这几句同时用在完整的提示句里）
    issueText: row.issue ? text(row.issue).replace(/[。.]$/, '') : undefined,
  }))
)

const desktop = computed(() => props.settings.DesktopSession)
const policy = computed(() => desktop.value?.IdleClosePolicy ?? 'logoff')
function saveDesktop(patch: NonNullable<GlobalConfig['DesktopSession']>) {
  return props.handleSettingGroupChange('DesktopSession', patch)
}
const confirmingPolicy = ref(false)
async function changePolicy(value: unknown) {
  if (value !== 'keep' && value !== 'disconnect' && value !== 'logoff') return
  if (value === policy.value || confirmingPolicy.value) return
  if (policy.value === 'logoff') {
    confirmingPolicy.value = true
    try {
      const confirmed = await openConfirm({
        tone: 'warning',
        title: text('idleConfirmTitle'),
        description: text('idleWarning'),
        okText: text('idleConfirmContinue'),
        cancelText: text('cancel'),
      })
      if (!confirmed) return
    } finally {
      confirmingPolicy.value = false
    }
  }
  void saveDesktop({ IdleClosePolicy: value })
}

const loggingOut = ref(false)
async function logout() {
  if (loggingOut.value) return
  loggingOut.value = true
  try {
    const outcome = await window.electronAPI.desktopSessionLogout?.()
    if (outcome === 'idle') message.info(text('idle'))
  } catch {
    message.error(text('closeFailed'))
  } finally {
    loggingOut.value = false
  }
}
async function open(queueIds: string[], key: string) {
  const launch = window.electronAPI?.desktopSessionOpen
  if (!launch || supported.value !== true) return
  starting.value = key
  try {
    await launch({
      queueIds: [...queueIds],
      resolution: resolution.value,
    })
  } catch {
    message.error(text('openFailed'))
  } finally {
    starting.value = null
  }
}

async function changeMinimizeToTray(value: boolean) {
  savingTrayPreference.value = true
  try {
    await saveConfig({ desktopSessionMinimizeToTray: value })
    minimizeToTray.value = value
  } catch {
    message.error(text('trayPreferenceSaveFailed'))
  } finally {
    savingTrayPreference.value = false
  }
}

const clearingCredentials = ref(false)
async function clearCredentials() {
  clearingCredentials.value = true
  try {
    const result = await window.electronAPI?.desktopSessionClearCredentials?.()
    if (!result || result.code) throw new Error()
    if (result.cleared) message.success(text('credentialsCleared'))
    else message.info(text('credentialsEmpty'))
  } catch {
    message.error(text('clearCredentialsFailed'))
  } finally {
    clearingCredentials.value = false
  }
}

function changeResolution(value: unknown) {
  if (value !== '1080p' && value !== '1440p' && value !== 'primary') return
  resolution.value = value
  void saveConfig({ desktopSessionResolution: value }).catch(() => undefined)
}

onMounted(async () => {
  void loadTargets()
  try {
    const config = await getConfig()
    minimizeToTray.value = config.desktopSessionMinimizeToTray === true
    if (
      config.desktopSessionResolution === 'primary' ||
      config.desktopSessionResolution === '1440p'
    )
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
          { value: '1080p', label: '1920 × 1080' },
          { value: '1440p', label: '2560 × 1440' },
          { value: 'primary', label: text('primaryResolution') },
        ]"
        @change="changeResolution"
      />
    </SettingRow>

    <SettingRow :label="text('minimizeToTray')">
      <a-switch
        :checked="minimizeToTray"
        :aria-label="text('minimizeToTray')"
        :loading="savingTrayPreference"
        @change="changeMinimizeToTray"
      />
    </SettingRow>

    <SettingRow stacked>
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
                <a-button
                  type="link"
                  size="small"
                  :disabled="supported !== true || !item.launchable"
                  :loading="starting === item.id"
                  @click="open([item.id], item.id)"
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

    <SettingRow :label="text('idlePolicy')">
      <a-select
        class="row-select"
        :value="policy"
        :aria-label="text('idlePolicy')"
        :options="
          ['logoff', 'disconnect', 'keep'].map(value => ({ value, label: text('idle_' + value) }))
        "
        @change="changePolicy"
      />
    </SettingRow>
    <a-alert v-if="policy !== 'logoff'" type="warning" show-icon :message="text('idleWarning')" />

    <template #footer>
      <div class="footer-actions">
        <a-button
          :disabled="supported !== true"
          :loading="clearingCredentials"
          @click="clearCredentials"
          >{{ text('clearCredentials') }}</a-button
        >
        <a-button
          danger
          :disabled="supported !== true || starting !== null || loggingOut"
          :loading="loggingOut"
          @click="logout"
          >{{ text('closeLogoff') }}</a-button
        >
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
          @click="open(launchIds, 'all')"
        >
          {{ text('openWithTasks') }}
        </a-button>
      </div>
    </template>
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
