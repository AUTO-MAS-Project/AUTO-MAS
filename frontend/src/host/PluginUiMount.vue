<script setup lang="ts">
import { computed, onErrorCaptured, onMounted, onScopeDispose, provide, watch } from 'vue'
import { panelDraftResetKey } from './panelRuntime'
import { StateView } from '@/components/ui'
import {
  usePluginUiRuntime,
  type PluginUiEditor,
  type PluginUiTarget,
  type WheelMount,
} from '@/host/usePluginUiRuntime'
import { connectionState, onConnected, onDisconnected } from '@/services/websocket/connection'
import { subscribe, unsubscribe } from '@/services/websocket/subscriptions'
import { WS_ID_PLUGIN, WS_PLUGIN_CAPABILITIES_UPDATED } from '@/services/websocket/types'

const props = defineProps<{
  mount: WheelMount
  target: PluginUiTarget
  editor: PluginUiEditor
  refresh: () => Promise<boolean>
}>()

const { status, loadedComponent, panelContext, start, stop, fail } = usePluginUiRuntime(
  () => props.editor
)
provide(
  panelDraftResetKey,
  computed(() => props.editor.draftReset ?? 0)
)
let cleanup: (() => void) | undefined

onErrorCaptured(err => {
  console.error(
    '[PluginUiMount] 插件界面渲染异常，已切换到预设界面:',
    props.mount.pluginName,
    props.mount.pageId,
    err
  )
  fail()
  return false
})

onMounted(() => {
  const connection = connectionState()
  let refreshing = false
  let generation = 0

  const mountKey = () =>
    [
      props.mount.pluginName,
      props.mount.pageId,
      props.mount.revision,
      props.mount.entry,
      props.mount.activationId,
      (props.mount.styles ?? []).join(','),
    ].join('|')

  const remount = () => {
    if (connection.value !== 'open') fail()
    else if (!refreshing) start(props.mount, props.target)
  }

  const refresh = async () => {
    const pending = ++generation
    const previousKey = mountKey()
    refreshing = true
    const available = await props.refresh().catch(() => false)
    if (generation !== pending) return
    refreshing = false
    if (!available) {
      fail()
      return
    }
    if (status.value === 'ready' && mountKey() === previousKey) return
    stop()
    remount()
  }

  const stopWatch = watch(
    [
      () => props.mount.pluginName,
      () => props.mount.pageId,
      () => props.mount.revision,
      () => props.mount.entry,
      () => props.mount.activationId,
      () => (props.mount.styles ?? []).join(','),
      () => props.target.kind,
      () => props.target.scriptId,
      () => props.target.userId,
      () => props.target.planId,
      () => props.target.day,
      () => props.target.configUid,
      () => props.target.pluginId,
      () => props.target.channelId,
    ],
    remount,
    { immediate: true, flush: 'sync' }
  )

  const subscription = subscribe(
    { id: WS_ID_PLUGIN, type: WS_PLUGIN_CAPABILITIES_UPDATED },
    refresh
  )
  const offConnected = onConnected(refresh)
  const offDisconnected = onDisconnected(() => {
    generation++
    refreshing = false
    fail()
  })
  cleanup = () => {
    generation++
    stopWatch()
    unsubscribe(subscription)
    offConnected()
    offDisconnected()
  }
})

onScopeDispose(() => cleanup?.())
</script>

<template>
  <template v-if="status !== 'error'">
    <StateView :loading="status === 'loading'" :empty="!loadedComponent" overlay-loading>
      <div
        v-if="loadedComponent && panelContext"
        class="mas-plugin-root"
        :data-plugin-id="mount.pluginName"
        :data-plugin-page="mount.pageId"
      >
        <!-- 正文与弹层宿主分槽承载，避免插件切换根节点时与 Portal 兄弟节点冲突。 -->
        <div class="mas-plugin-content">
          <component :is="loadedComponent" :panel="panelContext" />
        </div>
        <div class="mas-plugin-popup-host" data-mas-popup-host />
      </div>
    </StateView>
    <slot v-if="status === 'ready'" />
  </template>
  <slot v-else name="fallback" />
</template>

<style scoped>
.mas-plugin-content,
.mas-plugin-popup-host {
  display: contents;
}
</style>
