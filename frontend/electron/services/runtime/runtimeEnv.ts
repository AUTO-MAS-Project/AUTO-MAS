import { readBackendDocument } from '../backendConfig'
/**
 * Runtime 子进程的环境变量覆盖
 *
 * 应用环境始终显式传递，遥测另受开发环境与用户开关限制：
 * - 遥测：用户关闭匿名遥测时透传 `AUTO_MAS_TELEMETRY=disabled` 给 `auto-mas-runtime.exe`，
 *   让 Runtime 自己的上报也一并关闭；开启时不设该变量。`--offline` 是完全独立的网络开关
 *   （禁止任何联网尝试），不能拿来当遥测开关用；
 * - 运行环境由 Electron 打包状态与显式开发后端选择决定，经 Runtime 传给后端。
 *   开发环境额外禁用 Runtime 自身遥测；受监督时端口与退出仍遵守 Runtime 契约。
 *
 * 遥测开关的权威来源是后端持久化的 `GlobalConfig.Function.IfEnableTelemetry`
 * （`<dataRoot>/config/Config.json`），与 Electron 主进程自身 Sentry 开关（见 `../sentry.ts`
 * 的 `configureMainSentry`）读的是同一份配置、同一条「非 false 即视为开启」规则。`dataRoot`
 * 是用户数据根（`getAppRoot()`），不是 `--app-root`：`development` 模式下两者不是同一个目录。
 */

import { getLogger } from '../logger'
import { getApplicationEnvironment, isDevelopmentEnvironment } from '../instanceConfig'
import { resolveLocalRdpComponentRoot, RUNTIME_LOCAL_RDP_ROOT_ENV } from './launchConfig'

const logger = getLogger('Runtime环境变量')

/** 透传给 Runtime 的遥测开关环境变量名。 */
export const RUNTIME_TELEMETRY_ENV = 'AUTO_MAS_TELEMETRY'

/** 透传给 Runtime（再到后端）的应用环境标记变量名。 */
export const RUNTIME_APP_ENV = 'AUTO_MAS_ENV'

/** 出站代理环境变量名；Go 的 `ProxyFromEnvironment` 与 uv 都认这两个。 */
export const RUNTIME_HTTP_PROXY_ENV = 'HTTP_PROXY'
export const RUNTIME_HTTPS_PROXY_ENV = 'HTTPS_PROXY'

/** 代理白名单环境变量名。 */
export const RUNTIME_NO_PROXY_ENV = 'NO_PROXY'

/**
 * 本机地址一律不过代理。
 *
 * Runtime 自己的就绪探测已经写死 `Proxy: nil`，但这两个变量会被 Runtime 原样传给
 * `uv run` 再传给后端，后端的 httpx/requests 默认 `trust_env=True`，本机回环若被
 * 代理接管会直接打断前后端互调。
 */
const LOCAL_NO_PROXY = '127.0.0.1,localhost,::1'

/** 允许透传的代理协议；其余一律拒绝。 */
const ALLOWED_PROXY_PROTOCOLS = new Set(['http:', 'https:', 'socks5:', 'socks5h:'])

/** 后端持久化配置里本模块用到的字段。 */
interface BackendConfigShape {
  Function?: { IfEnableTelemetry?: unknown }
  Update?: { ProxyAddress?: unknown }
}

/**
 * 读取后端持久化配置（`<dataRoot>/config/Config.json`）。
 *
 * 文件不存在、JSON 损坏、内容不是对象都返回空对象，由各字段自己决定缺省行为。
 * 注意 `JSON.parse('null')` 与 `JSON.parse('[]')` 都是合法的，不排掉的话取字段时会
 * 抛出去打断整条启动——这个函数的调用点正是「初始化卡住」时唯一还能跑的那段。
 */
function readBackendConfig(dataRoot: string): BackendConfigShape {
  try {
    const parsed = readBackendDocument(dataRoot, 'setting.yaml', 'Config.json')
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return {}
    return parsed as BackendConfigShape
  } catch (error) {
    logger.warn(
      `读取后端配置失败，按缺省处理: ${error instanceof Error ? error.message : String(error)}`
    )
    return {}
  }
}

/**
 * 读取后端持久化配置里的遥测开关。
 *
 * 字段缺失或配置读不出来都按开启处理——只有明确写了 `false` 才是用户关闭过。
 */
function isTelemetryEnabled(config: BackendConfigShape): boolean {
  return config.Function?.IfEnableTelemetry !== false
}

/** 已经带了协议前缀，不再补默认协议。 */
const PROXY_SCHEME_PATTERN = /^[a-z][a-z0-9+.-]*:\/\//i

/**
 * 只有长得像 `[凭据@]主机[:端口]` 的裸地址才补默认协议。
 *
 * 不能像后端那样对任何无协议输入无脑加 `http://`：WHATWG URL 在 special scheme 下
 * 把 `\` 当作 `/`，`http://D:\虚拟C盘\MuMuPlayer-12.0\nx_main` 会被解析成主机名 `d`，
 * 于是那条真实见过的模拟器路径反而绕过了校验。
 */
const BARE_PROXY_HOST_PATTERN =
  /^(?:[^\s/@\\]+@)?(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9._-]+)(?::\d{1,5})?$/

/**
 * 日志里遮蔽代理地址中的凭据。
 *
 * `http://user:pass@host:port` 是合法写法，而 `frontend.log` 会被用户直接贴进 issue。
 */
function maskProxyCredentials(address: string): string {
  return address.replace(/:\/\/[^/@]*@/, '://***@')
}

/**
 * 读取并校验用户配置的出站代理地址（设置页「网络代理」，`Update.ProxyAddress`）。
 *
 * **必须严格校验**：这个字段在界面上没有任何约束，真机上见过用户把模拟器安装路径
 * （`D:\虚拟C盘\MuMuPlayer-12.0\nx_main`）填进去。把这种值原样导出成 `HTTPS_PROXY`
 * 会让 Runtime 一条网络路都走不通，比不设代理更糟，所以解析不出合法 URL、协议不在
 * 白名单里、或者没有主机名的，一律记 warn 后当作没配。
 *
 * **裸的 `主机[:端口]` 补 `http://`**，与后端同一字段的消费者对齐（`app/core/config.py`
 * 的 `GlobalConfig.proxy` 一直这么做）。否则 `127.0.0.1:7890` 这种写法后端认、这里不认，
 * 用户会看到「更新检查走了代理，Runtime 却还在裸连」——正是本函数要消灭的现象。
 * 但只对 `BARE_PROXY_HOST_PATTERN` 匹配的输入补，不像后端那样无脑加前缀。
 * 后端还放行 `socks4://`，而 Go 的 `ProxyFromEnvironment` 不支持，这里仍然拒绝。
 *
 * 返回可直接导出的地址字符串；没配或不合法时返回 null。
 */
function readProxyAddress(config: BackendConfigShape): string | null {
  const raw = config.Update?.ProxyAddress
  if (typeof raw !== 'string') return null

  const trimmed = raw.trim()
  if (trimmed.length === 0) return null

  const needsScheme = !PROXY_SCHEME_PATTERN.test(trimmed) && BARE_PROXY_HOST_PATTERN.test(trimmed)
  const normalized = needsScheme ? `http://${trimmed}` : trimmed
  const masked = maskProxyCredentials(normalized)

  let parsed: URL
  try {
    parsed = new URL(normalized)
  } catch {
    logger.warn(`代理地址不是合法 URL，已忽略: ${masked}`)
    return null
  }
  if (!ALLOWED_PROXY_PROTOCOLS.has(parsed.protocol)) {
    logger.warn(`代理地址协议 ${parsed.protocol} 不受支持，已忽略: ${masked}`)
    return null
  }
  if (parsed.hostname.length === 0) {
    logger.warn(`代理地址缺少主机名，已忽略: ${masked}`)
    return null
  }
  // 导出用户写的那串（仅补协议），不用 `URL.toString()`：它会加上没人需要的末尾斜杠，
  // 还会把凭据重新编码，反而与用户在设置页看到的值对不上。
  return normalized
}

/**
 * 构建传给 `RuntimeClient` 的环境变量覆盖。
 *
 * @param dataRoot 用户数据根，`config/Config.json` 所在处。
 * 始终含 `AUTO_MAS_ENV`；开发环境或用户关闭遥测时另含 `AUTO_MAS_TELEMETRY: 'disabled'`。
 *
 * 用户配了合法代理时另含 `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY`：Runtime 的 go-git
 * 与镜像下载器用的都是 `http.DefaultTransport.Clone()`，本来就认这两个变量，只是此前
 * 没有人设过——国内用户配了代理也照样裸连 github.com，受管工作区首次克隆在 cnb 之后
 * 落到 github 兜底时必挂。
 *
 * Runtime 仍将更新代理交给 uv。记下 Electron 原本的代理环境供后端恢复；
 * 不让本应用的更新代理进入它启动的游戏和外部启动器。
 */
export function buildRuntimeEnv(dataRoot: string): NodeJS.ProcessEnv {
  const config = readBackendConfig(dataRoot)
  const env: NodeJS.ProcessEnv = {
    [RUNTIME_APP_ENV]: getApplicationEnvironment(),
    [RUNTIME_LOCAL_RDP_ROOT_ENV]: resolveLocalRdpComponentRoot(dataRoot),
  }
  if (isDevelopmentEnvironment() || !isTelemetryEnabled(config)) {
    env[RUNTIME_TELEMETRY_ENV] = 'disabled'
  }
  const proxy = readProxyAddress(config)
  if (proxy) {
    const keys = [RUNTIME_HTTP_PROXY_ENV, RUNTIME_HTTPS_PROXY_ENV, RUNTIME_NO_PROXY_ENV]
    const baseline: NodeJS.ProcessEnv = {}
    for (const [key, value] of Object.entries(process.env)) {
      if (!keys.includes(key.toUpperCase())) continue
      baseline[key] = value
      // Windows 的环境变量不区分大小写；Linux 客户端也可能优先读取小写。
      env[key] = undefined
    }
    env.AUTO_MAS_UPDATE_PROXY_BASELINE = JSON.stringify(baseline)
    env[RUNTIME_HTTP_PROXY_ENV] = proxy
    env[RUNTIME_HTTPS_PROXY_ENV] = proxy
    env[RUNTIME_NO_PROXY_ENV] = LOCAL_NO_PROXY
    logger.info(`已向 Runtime 透传出站代理: ${maskProxyCredentials(proxy)}`)
  }
  return env
}
