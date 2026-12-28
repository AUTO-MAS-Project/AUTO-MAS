<template>
  <div
    ref="container"
    class="satellite-container"
    :class="{ 'is-pointing': pointingSatellite, 'is-dragging': dragging, 'is-storm': stormTint }"
    @pointerdown="handlePointerDown"
    @pointermove="handlePointerMove"
    @pointerup="handlePointerUp"
    @pointercancel="cancelPress"
    @pointerleave="handlePointerLeave"
  >
    <a-spin v-if="loading" size="large" class="loading-spinner" />
    <img v-if="staticImage" class="satellite-static" :src="staticImage" alt="" />
    <SatelliteHoverLabel
      ref="hoverLabel"
      :name="hoveredModule?.label ?? null"
      :status="hoveredStatus"
    />
    <!-- 低性能模式下没有实时场景，谈不上恢复 -->
    <SatelliteEffectsPausedChip
      v-if="effectsPaused && !performanceStore.lowPerformanceMode"
      @resume="performanceStore.homeEffectsManuallyResumed = true"
    />
    <SatelliteFloatLayer ref="floatLayer" />
    <SatelliteEggStage
      ref="eggStage"
      :launcher="!loading && !performanceStore.lowPerformanceMode"
    />
  </div>
</template>

<script setup lang="ts">
import { Color } from 'three'
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { useTheme } from '@/core/appearance/useTheme'
import { useScriptApi } from '@/core/scripts/useScriptApi'
import { fetchPluginScriptTypes } from '@/core/plugins/usePluginScriptTypes'
import { translate as t } from '@/core/i18n'
import {
  buildOrbitModules,
  centerIconUrl,
  orbitKeysByScriptId,
  type OrbitModule,
} from '@/modules/home/satellite-config'
import { useSatelliteStatus } from '@/modules/home/useSatelliteStatus'
import { requestUpdateCheck } from '@/core/update/useUpdateChecker'
import { usePerformanceStore } from '@/core/appearance/performance'
import { connectionState, onConnected } from '@/core/websocket/connection'
import { consumeFirstVisit } from '@/modules/home/satellite/eggs'
import type { FloatTextVariant } from '@/modules/home/satellite/floatText'
import { useSatelliteViewport } from '@/modules/home/satellite/useSatelliteViewport'
import { createAnimationFrameScheduler } from '@/modules/home/satellite/frameScheduler'
import type { CenterGlowMode } from '@/modules/home/satellite/motion'
import SatelliteEggStage from '@/modules/home/satellite/SatelliteEggStage.vue'
import SatelliteFloatLayer from '@/modules/home/satellite/SatelliteFloatLayer.vue'
import SatelliteHoverLabel from '@/modules/home/satellite/SatelliteHoverLabel.vue'
import { INTRO_IGNITE_MS, SatelliteScene, type ScreenPoint } from '@/modules/home/satellite/satelliteScene'
import { useSatelliteEggs } from '@/modules/home/satellite/useSatelliteEggs'
import { useSatellitePointer } from '@/modules/home/satellite/useSatellitePointer'
import { useSatelliteStill } from '@/modules/home/satellite/useSatelliteStill'
import SatelliteEffectsPausedChip from '@/modules/home/satellite/SatelliteEffectsPausedChip.vue'

const logger = window.electronAPI.getLogger('卫星动画')
const { isDark, antdTheme } = useTheme()
const { getScripts } = useScriptApi()
const performanceStore = usePerformanceStore()
// 卫星提示来自配置与持久化历史查询，由组件已有轮询刷新
const {
  statuses: satelliteStatuses,
  setScriptKeys: setSatelliteScriptKeys,
  refresh: refreshSatelliteStatuses,
} = useSatelliteStatus()

const container = ref<HTMLDivElement | null>(null)
const hoverLabel = ref<InstanceType<typeof SatelliteHoverLabel> | null>(null)
const eggStage = ref<InstanceType<typeof SatelliteEggStage> | null>(null)
const floatLayer = ref<InstanceType<typeof SatelliteFloatLayer> | null>(null)
const loading = ref(true)
/** 1999 暴雨期间画面泛黄，像老照片 */
const stormTint = ref(false)
/** 指针停在卫星上时显示手型；中心图标的连点是彩蛋，不提示可点 */
const pointingSatellite = ref(false)
const hoveredSatellite = ref<number | null>(null)
const hoveredModule = shallowRef<OrbitModule | null>(null)

/** 实时场景；低性能模式下为 null，所有动画、交互、彩蛋都跟着它一起没有 */
let scene: SatelliteScene | null = null
let pendingScene: SatelliteScene | null = null
/** 上轨道的卫星：挂载时按插件声明的游戏构建。 */
let visibleModules: OrbitModule[] | null = null
const updateAvailable = ref(false)
const centerGlowMode = computed<CenterGlowMode>(() =>
  updateAvailable.value ? 'rainbow' : new Color(antdTheme.value.token.colorPrimary).getHex()
)
let isUnmounted = false
let disposeBackendReadyListener: (() => void) | null = null
let lastFrameAt: number | null = null
const { suspended, observe, startStatusPolling, stopStatusPolling } = useSatelliteViewport(
  container,
  handleResize,
  refreshSatelliteStatuses
)
const frameScheduler = createAnimationFrameScheduler(requestAnimationFrame, cancelAnimationFrame)
/** 低性能模式下只放这张静态图，没有实时场景 */
const {
  image: staticImage,
  render: renderStill,
  schedule: scheduleStill,
  clear: clearStill,
} = useSatelliteStill({
  getContainer: () => container.value,
  getModules: () => visibleModules,
  getStatuses: () => satelliteStatuses.value,
  getCenterGlowMode: () => centerGlowMode.value,
  isDark: () => isDark.value,
  isWanted: () => !isUnmounted && !suspended.value && performanceStore.lowPerformanceMode,
})
const eggs = useSatelliteEggs({
  getScene: () => scene,
  getStage: () => eggStage.value,
  spawnText,
  getContainerSize: () =>
    container.value
      ? { width: container.value.clientWidth, height: container.value.clientHeight }
      : null,
  setStormTint: on => {
    stormTint.value = on
  },
  requestRender,
})
const {
  dragging,
  handlePointerDown,
  handlePointerMove,
  handlePointerUp,
  handlePointerLeave,
  cancelPress,
  updateCoreCharge,
} = useSatellitePointer({
  getScene: () => scene,
  getContainer: () => container.value,
  isBackgrounded: () => suspended.value,
  setHovered,
  spawnText,
  requestRender,
  onCenterTap: eggs.pokeCenter,
  onSatelliteTap: handleSatelliteTap,
  onEmptyPress: eggs.tryCatchMeteor,
})

const hoveredStatus = computed(() =>
  hoveredModule.value ? satelliteStatuses.value.get(hoveredModule.value.key) : undefined
)

/** 脚本运行期间动效自动暂停；手动恢复状态在 performance store 里（随本轮任务生效），任务清零后由 store 复位 */
const effectsPaused = computed(
  () => performanceStore.homeEffectsPaused && !performanceStore.homeEffectsManuallyResumed
)

// ==================== 监听 ====================

watch(centerGlowMode, mode => {
  scene?.setCenterGlowMode(mode)
  requestRender()
  scheduleStill()
})

watch(isDark, dark => {
  scene?.setDark(dark)
  requestRender()
  scheduleStill()
})

// 配置／历史查询更新后同步刷新展示
watch(satelliteStatuses, statuses => {
  scene?.setStatuses(statuses)
  requestRender()
  scheduleStill()
})

// 低性能模式只留一张静态图：切进去就拆掉实时场景拍一张，切回来再搭实时场景
watch(
  () => performanceStore.lowPerformanceMode,
  () => void applyMode()
)

watch(suspended, async inactive => {
  if (inactive) {
    frameScheduler.cancel()
    stopStatusPolling()
    cancelPress()
    setHovered(null)
    scene?.pauseOrbit()
    scene?.clearEffects()
    return
  }

  await nextTick()
  if (isUnmounted || suspended.value) return
  if (performanceStore.lowPerformanceMode && !staticImage.value) void renderStill()
  else scheduleStill()

  if (scene) {
    scene.resize()
    scene.skipAppear()
    scene.setStatuses(satelliteStatuses.value)
  }
  lastFrameAt = null
  requestRender()
  void waitBackendReady().then(() => {
    if (isUnmounted || suspended.value) return
    startStatusPolling()
  })
})

// 脚本运行暂停不用硬停：帧循环画完闲置帧后在 drawFrame 里自然停；
// 暂停时关掉背景流星（不然每次补帧都撞上过期的 nextMeteorAt，卫星冻着流星照飞）；
// 恢复（任务清零或点了继续）时补一帧重新拉起循环
watch(effectsPaused, paused => {
  scene?.setMeteorsEnabled(!paused)
  if (paused) {
    scene?.pauseOrbit()
    return
  }
  lastFrameAt = null
  requestRender()
})

// ==================== 生命周期 ====================

onMounted(async () => {
  await waitBackendReady()
  if (isUnmounted) return

  try {
    visibleModules = await loadVisibleModules()
    await applyMode()
  } catch (err) {
    logger.error(`初始化场景失败: ${String(err)}`)
  } finally {
    loading.value = false
  }
  if (isUnmounted) return

  observe()
  window.addEventListener('keydown', eggs.handleKeydown)

  startStatusPolling()

  // 有新版本时中心光晕换成彩虹
  try {
    const updateRes = await requestUpdateCheck(false)
    if (updateRes.code === 200 && updateRes.if_need_update && !isUnmounted) {
      updateAvailable.value = true
    }
  } catch {
    // 静默失败，保持主题色
  }
})

onUnmounted(() => {
  isUnmounted = true
  disposeBackendReadyListener?.()
  window.removeEventListener('keydown', eggs.handleKeydown)
  stopStatusPolling()
  clearStill()
  teardownLive()
})

// ==================== 场景 ====================

// 后端未就绪（主 WS 未 open）时不发请求：启动遮罩期间立即初始化会把脚本列表与
// 配置查询打向尚未监听的端口，请求直接以 "Network Error" 弹错，卫星也会整场不渲染。
function waitBackendReady(): Promise<void> {
  if (connectionState().value === 'open') return Promise.resolve()
  return new Promise(resolve => {
    disposeBackendReadyListener = onConnected(() => {
      disposeBackendReadyListener = null
      resolve()
    })
  })
}

/** 插件声明决定显示哪些游戏，托管实例用于汇总游戏运行状态。 */
async function loadVisibleModules(): Promise<OrbitModule[]> {
  let userScripts: Awaited<ReturnType<typeof getScripts>> = []
  let declarations: Awaited<ReturnType<typeof fetchPluginScriptTypes>> | undefined
  try {
    ;[userScripts, declarations] = await Promise.all([getScripts(), fetchPluginScriptTypes()])
  } catch (err) {
    logger.warn(`获取脚本列表失败，按空集合处理: ${String(err)}`)
  }

  const modules = buildOrbitModules(userScripts, declarations?.byScriptKey.values() ?? [], t)
  setSatelliteScriptKeys(orbitKeysByScriptId(modules))
  if (modules.length === 0) {
    logger.info('没有可显示的卫星模块，仅渲染中心图标和轨道')
  }
  return modules
}

/** 按当前性能模式摆出实时场景或静态图 */
async function applyMode(): Promise<void> {
  if (isUnmounted || !visibleModules) return

  if (performanceStore.lowPerformanceMode) {
    teardownLive()
    await renderStill()
    return
  }

  clearStill()
  if (!scene && !pendingScene) {
    await startLive()
  }
}

async function startLive(): Promise<void> {
  if (!container.value || !visibleModules) return

  const created = new SatelliteScene(container.value, { isDark: isDark.value })
  pendingScene = created
  try {
    const loaded = await created.load(centerIconUrl, visibleModules, {
      onTextureRecovered: requestRender,
    })
    if (!loaded || pendingScene !== created) {
      created.dispose()
      return
    }
  } catch (err) {
    created.dispose()
    throw err
  } finally {
    if (pendingScene === created) pendingScene = null
  }

  scene = created
  // 加载图片期间主题、状态可能已经变了，watcher 那时还够不着场景
  scene.setDark(isDark.value)
  scene.setStatuses(satelliteStatuses.value)
  scene.setCenterGlowMode(centerGlowMode.value)
  // 挂载时已在暂停中就别放背景流星（watcher 只在变化时触发，这里补初始状态）
  scene.setMeteorsEnabled(!effectsPaused.value)
  // 记下此刻已经在跑的脚本：之后看着它开跑才喊「启动」

  const now = Date.now()
  if (suspended.value || effectsPaused.value) {
    scene.skipAppear()
  } else if (consumeFirstVisit()) {
    // 本次启动应用后第一次进主页：曲速跃迁进场，星核点燃时卫星再甩出来
    scene.startIntro(now)
    scene.startAppear(now + INTRO_IGNITE_MS)
  } else {
    scene.startAppear(now)
  }
  lastFrameAt = null
  requestRender()
}

/** 拆掉实时场景连同它的帧循环、手势、彩蛋和浮字 */
function teardownLive(): void {
  frameScheduler.cancel()
  cancelPress()
  setHovered(null)
  eggs.dispose()
  floatLayer.value?.clear()
  pendingScene?.dispose()
  pendingScene = null
  scene?.dispose()
  scene = null
}

/** 实时场景逐帧连续画；脚本运行暂停期间只把在飞的动效放完，闲置就停，查询结果变化时补一帧 */
function drawFrame(): void {
  if (isUnmounted || !scene || suspended.value) return

  const now = Date.now()
  // 系统时间被往回调时帧间隔会是负的，按 0 算
  const dt = lastFrameAt === null ? 16 : Math.min(100, Math.max(0, now - lastFrameAt))
  lastFrameAt = now
  updateCoreCharge()
  eggs.checkDizzy(dt, now)

  const busy = scene.renderFrame(now, effectsPaused.value)
  updateLabelPosition()
  if (!effectsPaused.value || busy) {
    frameScheduler.request(drawFrame)
  }
}

function requestRender(): void {
  if (isUnmounted || !scene || suspended.value) return
  frameScheduler.request(drawFrame)
}

function handleResize(): void {
  if (suspended.value) return
  scene?.resize()
  requestRender()
  scheduleStill()
}

// ==================== 悬停标签 ====================

function setHovered(index: number | null): void {
  if (hoveredSatellite.value === index) return
  hoveredSatellite.value = index
  pointingSatellite.value = index !== null
  scene?.setHovered(index)
  syncHoveredModule(index)
  requestRender()
}

/** 交接中点切换标签、状态和悬停彩蛋，避免继续使用原位置上的游戏。 */
function syncHoveredModule(index: number | null): void {
  const iconIndex = index === null ? null : scene?.moduleIndex(index)
  const module = iconIndex == null ? null : (visibleModules?.[iconIndex] ?? null)
  if (hoveredModule.value === module) return
  hoveredModule.value = module
  eggs.onHoverChange(index)
}

function updateLabelPosition(): void {
  const index = hoveredSatellite.value
  if (index === null || !scene) return
  syncHoveredModule(index)
  const point = scene.projectSatellite(index)
  if (point) hoverLabel.value?.moveTo(point)
}

// ==================== 交互 ====================

function handleSatelliteTap(index: number, now: number): void {
  if (!scene) return
  scene.pulse(index, now)
  eggs.pokeSatellite(index)
}

function spawnText(point: ScreenPoint, text: string, variant: FloatTextVariant): void {
  if (isUnmounted) return
  floatLayer.value?.spawn(point, text, variant)
}
</script>

<style scoped>
.satellite-container {
  width: 100%;
  /* 窗口越宽卫星区域越高：450 起步，宽屏上给星系多一点纵深 */
  height: clamp(450px, 36vw, 580px);
  position: relative;
  overflow: hidden;
  user-select: none;
}

.satellite-container.is-pointing {
  cursor: pointer;
}

.satellite-container.is-dragging {
  cursor: grabbing;
}

/* 1999 暴雨：画面褪成老照片的颜色 */
.satellite-container :deep(canvas) {
  transition: filter 900ms ease;
}

.satellite-container.is-storm :deep(canvas) {
  filter: sepia(0.75) saturate(0.8) contrast(1.05);
}

/* 低性能模式的静态图，和实时画布一样铺满 */
.satellite-static {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}

.loading-spinner {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
}
</style>
