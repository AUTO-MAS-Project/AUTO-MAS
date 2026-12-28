<template>
  <div
    ref="container"
    class="satellite-container"
    :class="{ 'is-pointing': pointingSatellite }"
    @click="handleClick"
    @pointermove="handlePointerMove"
    @pointerleave="handlePointerLeave"
    @pointerdown="handlePointerDown"
    @pointerup="releaseCenter"
    @pointercancel="releaseCenter"
  >
    <a-spin v-if="loading" size="large" class="loading-spinner" />
    <!-- 低性能模式下动效本来就停着，恢复按钮恢复不了它 -->
    <SatelliteEffectsPausedChip
      v-if="effectsPaused && !performanceStore.lowPerformanceMode"
      @resume="performanceStore.homeEffectsManuallyResumed = true"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTheme } from '@/core/appearance/useTheme'
import { useScriptApi } from '@/core/scripts/useScriptApi'
import { fetchPluginScriptTypes } from '@/core/plugins/usePluginScriptTypes'
import {
  buildOrbitModules,
  centerIconUrl,
  orbitKeysByScriptId,
} from '@/modules/home/satellite-config'
import { useSatelliteStatus } from '@/modules/home/useSatelliteStatus'
import { requestUpdateCheck } from '@/core/update/useUpdateChecker'
import { usePerformanceStore } from '@/core/appearance/performance'
import { connectionState, onConnected } from '@/core/websocket/connection'
import { createCenterPokeCounter } from '@/modules/home/satellite/centerPoke'
import { useSatelliteViewport } from '@/modules/home/satellite/useSatelliteViewport'
import { createAnimationFrameScheduler } from '@/modules/home/satellite/frameScheduler'
import { SatelliteScene, type SatellitePick } from '@/modules/home/satellite-classic/satelliteScene'
import SatelliteEffectsPausedChip from '@/modules/home/satellite/SatelliteEffectsPausedChip.vue'

/** 同时在飞的浮字上限；快速连点时先到的先让位，免得 DOM 和合成层无限堆 */
const MAX_STAR_BURSTS = 12

const { t } = useI18n()
const logger = window.electronAPI.getLogger('卫星动画')
const { isDark } = useTheme()
const { getScripts } = useScriptApi()
const performanceStore = usePerformanceStore()
// 卫星提示来自配置与持久化历史查询，由组件已有轮询刷新
const {
  statuses: satelliteStatuses,
  setScriptKeys: setSatelliteScriptKeys,
  refresh: refreshSatelliteStatuses,
} = useSatelliteStatus()

const container = ref<HTMLDivElement | null>(null)
const loading = ref(true)
/** 指针停在卫星上时显示手型；中心图标的连点是彩蛋，不提示可点 */
const pointingSatellite = ref(false)
/** 脚本运行期间动效自动暂停；手动恢复状态在 performance store 里（随本轮任务生效），任务清零后由 store 复位 */
const effectsPaused = computed(
  () => performanceStore.homeEffectsPaused && !performanceStore.homeEffectsManuallyResumed
)

let scene: SatelliteScene | null = null
let pendingScene: SatelliteScene | null = null
let isUnmounted = false
let disposeBackendReadyListener: (() => void) | null = null
const { suspended, observe, startStatusPolling, stopStatusPolling } = useSatelliteViewport(
  container,
  handleResize,
  refreshSatelliteStatuses
)
const frameScheduler = createAnimationFrameScheduler(requestAnimationFrame, cancelAnimationFrame)
const centerPoke = createCenterPokeCounter()
const activeStarBursts: HTMLSpanElement[] = []

// ==================== 监听 ====================

watch(isDark, dark => {
  scene?.setDark(dark)
  requestRender()
})

// 配置／历史查询更新后同步刷新展示
watch(satelliteStatuses, statuses => {
  scene?.setStatuses(statuses)
  requestRender()
})

watch(
  () => performanceStore.lowPerformanceMode,
  lowPerformanceMode => {
    if (!scene) return

    scene.setLowPerformance(lowPerformanceMode)
    if (lowPerformanceMode) {
      // 彩蛋跟着低性能模式一起收掉：不然会停在一张静止的彩虹图上，补渲一帧还会跳一次色相
      scene.setCenterRainbow(false)
      scene.resetCenterPress()
      scene.skipAppear()
    }
    requestRender()
  }
)

watch(suspended, async inactive => {
  if (inactive) {
    frameScheduler.cancel()
    stopStatusPolling()
    scene?.pauseOrbit()
    scene?.clearPulses()
    return
  }

  await nextTick()
  if (isUnmounted || suspended.value) return

  if (scene) {
    scene.resize()
    scene.skipAppear()
    scene.setStatuses(satelliteStatuses.value)
  }
  requestRender()
  void waitBackendReady().then(() => {
    if (isUnmounted || suspended.value) return
    startStatusPolling()
  })
})

// 脚本运行暂停不用硬停：帧循环画完闲置帧后在 drawFrame 里自然停；
// 恢复（任务清零或点了继续）时补一帧重新拉起循环
watch(effectsPaused, paused => {
  if (paused) scene?.pauseOrbit()
  else requestRender()
})

// ==================== 生命周期 ====================

onMounted(async () => {
  await waitBackendReady()
  if (isUnmounted) return

  try {
    await initScene()
  } catch (err) {
    logger.error(`初始化场景失败: ${String(err)}`)
  } finally {
    loading.value = false
  }
  if (isUnmounted || !scene || !container.value) return

  requestRender()
  observe()

  startStatusPolling()

  // 有新版本时中心光晕换成彩虹
  try {
    const updateRes = await requestUpdateCheck(false)
    if (updateRes.code === 200 && updateRes.if_need_update && !isUnmounted) {
      scene?.setCenterGlowMode('rainbow')
      requestRender()
    }
  } catch {
    // 静默失败，保持绿色
  }
})

onUnmounted(() => {
  isUnmounted = true
  disposeBackendReadyListener?.()
  frameScheduler.cancel()
  stopStatusPolling()
  disposeStarBursts()
  pendingScene?.dispose()
  pendingScene = null
  scene?.dispose()
  scene = null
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

async function initScene(): Promise<void> {
  let userScripts: Awaited<ReturnType<typeof getScripts>> = []
  let declarations: Awaited<ReturnType<typeof fetchPluginScriptTypes>> | undefined
  try {
    ;[userScripts, declarations] = await Promise.all([getScripts(), fetchPluginScriptTypes()])
  } catch (err) {
    logger.warn(`获取脚本列表失败，按空集合处理: ${String(err)}`)
  }
  if (!container.value || isUnmounted) return

  const modules = buildOrbitModules(userScripts, declarations?.byScriptKey.values() ?? [], t)
  setSatelliteScriptKeys(orbitKeysByScriptId(modules))
  if (modules.length === 0) {
    logger.info('没有可显示的卫星模块，仅渲染中心图标和轨道')
  }

  const created = new SatelliteScene(container.value, {
    lowPerformance: performanceStore.lowPerformanceMode,
    isDark: isDark.value,
  })
  pendingScene = created
  try {
    const loaded = await created.load(centerIconUrl, modules, { onTextureRecovered: requestRender })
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
  // 加载图片期间主题或低性能模式可能已经变了，watcher 那时还够不着场景
  scene.setDark(isDark.value)
  scene.setLowPerformance(performanceStore.lowPerformanceMode)
  scene.setStatuses(satelliteStatuses.value)
  if (performanceStore.isLowPower || effectsPaused.value) {
    scene.skipAppear()
  } else {
    scene.startAppear(performance.now())
  }
}

/** 画一帧。平时逐帧连续画；低性能模式与脚本运行暂停只在有变化时补一帧，点击光流放完之前例外 */
function drawFrame(timestamp: number): void {
  if (isUnmounted || !scene || suspended.value) return

  const animating = scene.renderFrame(timestamp, effectsPaused.value)
  if (
    animating ||
    (scene.hasContinuousMotion && !performanceStore.isLowPower && !effectsPaused.value)
  ) {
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
}

// ==================== 交互 ====================

function pickAt(event: MouseEvent): SatellitePick {
  if (!scene || suspended.value) return null
  return scene.pick(event.clientX, event.clientY)
}

function handlePointerMove(event: PointerEvent): void {
  pointingSatellite.value = typeof pickAt(event) === 'number'
}

function handlePointerLeave(): void {
  pointingSatellite.value = false
  releaseCenter()
}

/** 按在中心图标上时给它一个压扁的形变，松开还原 */
function handlePointerDown(event: PointerEvent): void {
  // 低性能模式下动画循环是停的，按压形变和浮字都不会动，这俩干脆别做；
  // 只认主键，右键 / 中键不会产生 click，冒了字也不算连点
  if (event.button !== 0 || performanceStore.isLowPower || pickAt(event) !== 'center') return
  if (scene?.setCenterPressed(true)) requestRender()
  spawnStarBurst(event.clientX, event.clientY)
}

function releaseCenter(): void {
  if (scene?.setCenterPressed(false)) requestRender()
}

function handleClick(event: MouseEvent): void {
  const target = pickAt(event)
  if (target === 'center') {
    registerCenterPoke()
    return
  }
  if (target !== null && scene) {
    scene.pulse(target, performance.now())
    requestRender()
  }
}

function registerCenterPoke(): void {
  // 低性能模式下彩虹不会流动，触发了也只是一张静止的图，不给机会
  if (!scene || performanceStore.isLowPower) return

  const hit = centerPoke.poke(performance.now(), scene.isCenterRainbow)
  if (!hit) return
  scene.setCenterRainbow(true)
  requestRender()
  logger.info(hit === 'guarantee' ? '中心图标彩蛋触发：连点保底' : '中心图标彩蛋触发：炫彩图标')
}

// ==================== 浮字 ====================

function removeStarBurst(element: HTMLSpanElement): void {
  element.getAnimations().forEach(animation => animation.cancel())
  element.remove()
}

/** 组件销毁时把还在飞的浮字连同动画一起收掉 */
function disposeStarBursts(): void {
  activeStarBursts.forEach(removeStarBurst)
  activeStarBursts.length = 0
}

/** 在点击处冒一句 star！，加速往上方飘走；彩蛋亮起来之后这句字是彩虹色的 */
function spawnStarBurst(clientX: number, clientY: number): void {
  if (!container.value || isUnmounted) return

  const bounds = container.value.getBoundingClientRect()
  const element = document.createElement('span')
  element.className = scene?.isCenterRainbow ? 'star-burst star-burst-rainbow' : 'star-burst'
  element.textContent = t('core.home.satelliteEgg.star')
  element.style.left = `${clientX - bounds.left}px`
  element.style.top = `${clientY - bounds.top}px`
  container.value.appendChild(element)
  activeStarBursts.push(element)

  while (activeStarBursts.length > MAX_STAR_BURSTS) {
    const oldest = activeStarBursts.shift()
    if (oldest) {
      removeStarBurst(oldest)
    }
  }

  // 左右随机偏一点，整体向上；缓动是强 ease-in，越飞越快
  const driftX = (Math.random() - 0.5) * 90
  const riseY = 220 + Math.random() * 140
  const spin = (Math.random() - 0.5) * 50
  const animation = element.animate(
    [
      { transform: 'translate(-50%, -50%) scale(0.6)', opacity: 0 },
      {
        offset: 0.22,
        transform: `translate(calc(-50% + ${driftX * 0.3}px), calc(-50% - ${riseY * 0.3}px)) scale(1.08) rotate(${spin * 0.35}deg)`,
        opacity: 1,
      },
      {
        transform: `translate(calc(-50% + ${driftX}px), calc(-50% - ${riseY}px)) scale(0.92) rotate(${spin}deg)`,
        opacity: 0,
      },
    ],
    { duration: 1150, easing: 'cubic-bezier(0.5, 0, 1, 1)', fill: 'forwards' }
  )
  animation.onfinish = () => {
    const index = activeStarBursts.indexOf(element)
    if (index >= 0) {
      activeStarBursts.splice(index, 1)
    }
    element.remove()
  }
}
</script>

<style scoped>
.satellite-container {
  width: 100%;
  height: 400px;
  position: relative;
  overflow: hidden;
}

.satellite-container.is-pointing {
  cursor: pointer;
}

.loading-spinner {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
}

/* 浮字是运行时创建的，不在模板里，scoped 的选择器要用 :deep 才管得到 */
.satellite-container :deep(.star-burst) {
  position: absolute;
  /* 浮字得压在场景画布上面才看得见 */
  z-index: 10;
  transform: translate(-50%, -50%);
  font-size: 17px;
  font-weight: 800;
  letter-spacing: 0.02em;
  color: var(--ant-color-warning);
  text-shadow: 0 1px 4px rgba(0, 0, 0, 0.18);
  pointer-events: none;
  white-space: nowrap;
  will-change: transform, opacity;
}

.satellite-container :deep(.star-burst-rainbow) {
  background-image: linear-gradient(90deg, #ff5f6d, #ffc371, #47e5bc, #4facfe, #b06ab3, #ff5f6d);
  background-size: 200% auto;
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  -webkit-text-fill-color: transparent;
  text-shadow: none;
  animation: star-rainbow 1.2s linear infinite;
}

@keyframes star-rainbow {
  to {
    background-position: 200% center;
  }
}
</style>
