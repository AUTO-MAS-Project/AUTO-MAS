import axios, { type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'
import { isRemoteWeb } from '@/core/runtime/environment'
import type { ElectronAPI } from '@/core/types/electron'
import type {
  InstalledAppearance,
  OnlineAppearanceItem,
  OnlineAppearancePreview,
} from '@/core/appearance/appearance'

const DEMO_QUERY_KEY = 'demo'

export function isBrowserDemoMode(): boolean {
  if (!import.meta.env.DEV || isRemoteWeb || typeof window === 'undefined') return false
  try {
    return new URLSearchParams(window.location.search).get(DEMO_QUERY_KEY) === '1'
  } catch {
    return false
  }
}

// ==================== 离线 SVG 封面与壁纸（用于主题商店画廊与自定义壁纸验收） ====================

const svgDataUrl = (svg: string) =>
  `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg.trim())}`

const DEMO_WALLPAPER_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 1000" width="1600" height="1000">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0b1224"/>
      <stop offset="50%" stop-color="#142347"/>
      <stop offset="100%" stop-color="#1c1538"/>
    </linearGradient>
    <radialGradient id="g1" cx="25%" cy="22%" r="48%">
      <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.38"/>
      <stop offset="100%" stop-color="#38bdf8" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="g2" cx="78%" cy="74%" r="45%">
      <stop offset="0%" stop-color="#a855f7" stop-opacity="0.34"/>
      <stop offset="100%" stop-color="#a855f7" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect width="1600" height="1000" fill="url(#bg)"/>
  <rect width="1600" height="1000" fill="url(#g1)"/>
  <rect width="1600" height="1000" fill="url(#g2)"/>
  <g fill="none" stroke="#93c5fd" stroke-opacity="0.22" stroke-width="1.5">
    <ellipse cx="1050" cy="480" rx="520" ry="190" transform="rotate(-14 1050 480)"/>
    <ellipse cx="1050" cy="480" rx="360" ry="130" transform="rotate(-14 1050 480)"/>
    <ellipse cx="1050" cy="480" rx="200" ry="72" transform="rotate(-14 1050 480)"/>
  </g>
  <circle cx="1050" cy="480" r="24" fill="#60a5fa" fill-opacity="0.65"/>
  <circle cx="630" cy="390" r="8" fill="#38bdf8"/>
  <circle cx="1390" cy="540" r="10" fill="#c084fc"/>
  <circle cx="960" cy="310" r="6" fill="#4ade80"/>
</svg>`

const makeCoverSvg = (title: string, subtitle: string, c1: string, c2: string, accent: string) =>
  svgDataUrl(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360" width="640" height="360">
    <defs>
      <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="${c1}"/>
        <stop offset="100%" stop-color="${c2}"/>
      </linearGradient>
    </defs>
    <rect width="640" height="360" rx="16" fill="url(#g)"/>
    <circle cx="510" cy="110" r="110" fill="${accent}" fill-opacity="0.18"/>
    <ellipse cx="470" cy="210" rx="150" ry="52" fill="none" stroke="${accent}" stroke-opacity="0.45" stroke-width="2" transform="rotate(-12 470 210)"/>
    <rect x="36" y="42" width="132" height="276" rx="12" fill="#ffffff" fill-opacity="0.12" stroke="#ffffff" stroke-opacity="0.22"/>
    <rect x="184" y="42" width="420" height="58" rx="12" fill="#ffffff" fill-opacity="0.14" stroke="#ffffff" stroke-opacity="0.22"/>
    <rect x="184" y="116" width="200" height="202" rx="12" fill="#ffffff" fill-opacity="0.1" stroke="#ffffff" stroke-opacity="0.18"/>
    <rect x="400" y="116" width="204" height="202" rx="12" fill="#ffffff" fill-opacity="0.1" stroke="#ffffff" stroke-opacity="0.18"/>
    <text x="54" y="258" fill="#ffffff" font-family="sans-serif" font-size="22" font-weight="700">${title}</text>
    <text x="54" y="286" fill="#e2e8f0" font-family="sans-serif" font-size="13">${subtitle}</text>
  </svg>`)

const DEMO_WALLPAPER_URL = svgDataUrl(DEMO_WALLPAPER_SVG)

const DEMO_ONLINE_COVERS: Record<string, string> = {
  'orbital-obsidian': makeCoverSvg('星轨曜石', '深色通透毛玻璃 · 含自定义壁纸', '#0f172a', '#1e1b4b', '#38bdf8'),
  'skyline-mist': makeCoverSvg('晴空浅灰', '浅色通透毛玻璃外观', '#dbeafe', '#e0e7ff', '#2563eb'),
  'rhodes-terminal': makeCoverSvg('罗德岛终端', '高对比冷灰调度台', '#111827', '#1f2937', '#22d3ee'),
  'aurora-violet': makeCoverSvg('极光星紫', '亮暗双模式强调主题', '#1e1b4b', '#312e81', '#a855f7'),
}

const DEMO_APPEARANCE_PACKS: Record<string, InstalledAppearance> = {
  'demo:orbital-obsidian': {
    id: 'demo:orbital-obsidian',
    name: '星轨曜石 · 轨道壁纸',
    description: '带深空星轨壁纸与半透明毛玻璃表面的演示外观包',
    formatVersion: 1,
    mode: 'dark',
    tokens: {
      colorPrimary: '#38bdf8',
      colorBgLayout: '#0b1224',
      colorBgContainer: '#151d32',
      colorBgElevated: '#1d2742',
    },
    background: {
      path: 'wallpaper.svg',
      opacity: 1,
      surfaceOpacity: 0.78,
      size: 'cover',
      position: 'center',
    },
    backgroundUrl: DEMO_WALLPAPER_URL,
    previewUrl: DEMO_ONLINE_COVERS['orbital-obsidian'],
  },
  'demo:skyline-mist': {
    id: 'demo:skyline-mist',
    name: '晴空浅灰 · 浅色玻璃',
    description: '清爽浅色冷蓝界面外观',
    formatVersion: 1,
    mode: 'light',
    tokens: {
      colorPrimary: '#2563eb',
      colorBgLayout: '#eef4fb',
      colorBgContainer: '#ffffff',
      colorBgElevated: '#f8fbff',
    },
    previewUrl: DEMO_ONLINE_COVERS['skyline-mist'],
  },
}

const DEMO_ONLINE_ITEMS: OnlineAppearanceItem[] = [
  {
    categoryKey: 'theme',
    fileKey: 'orbital-obsidian',
    displayName: '星轨曜石 · 轨道壁纸',
    description: '内置深空星轨壁纸与毛玻璃表面，支持点击「试穿」或「安装」实时预览自定义壁纸效果。',
    ownerUsername: 'AUTO-MAS Design',
    publishedVersionNo: 2,
    publishedAt: '2026-04-12T10:30:00Z',
    updatedAt: '2026-04-12T10:30:00Z',
    installed: { appearanceId: 'demo:orbital-obsidian', versionNo: 2 },
    hasCover: true,
    downloadCount: 2840,
    tags: ['暗色', '毛玻璃', '壁纸'],
  },
  {
    categoryKey: 'theme',
    fileKey: 'skyline-mist',
    displayName: '晴空浅灰 · 浅色玻璃',
    description: '高可读冷灰浅色主题，针对日间长时间运维调度优化对比度。',
    ownerUsername: 'AUTO-MAS Community',
    publishedVersionNo: 1,
    publishedAt: '2026-04-10T08:15:00Z',
    updatedAt: '2026-04-10T08:15:00Z',
    installed: null,
    hasCover: true,
    downloadCount: 1620,
    tags: ['浅色', '极简', '高对比'],
  },
  {
    categoryKey: 'theme',
    fileKey: 'rhodes-terminal',
    displayName: '罗德岛终端 · 青蓝指挥台',
    description: '偏工业调度终端风格的青色强调色与深邃中性层。',
    ownerUsername: 'PRTS-UI',
    publishedVersionNo: 3,
    publishedAt: '2026-04-08T14:20:00Z',
    updatedAt: '2026-04-08T14:20:00Z',
    installed: null,
    hasCover: true,
    downloadCount: 4190,
    tags: ['终端', '青色', '暗色'],
  },
  {
    categoryKey: 'theme',
    fileKey: 'aurora-violet',
    displayName: '极光星紫 · 双模外观',
    description: '适配紫色强调色在亮暗双模式下的高对比胶囊与轨道边界。',
    ownerUsername: 'AUTO-MAS ThemeLab',
    publishedVersionNo: 1,
    publishedAt: '2026-04-05T19:00:00Z',
    updatedAt: '2026-04-05T19:00:00Z',
    installed: null,
    hasCover: true,
    downloadCount: 980,
    tags: ['双模', '紫色', '现代'],
  },
]

const demoInstalledPacks = new Map<string, InstalledAppearance>(
  Object.entries(DEMO_APPEARANCE_PACKS)
)
const demoPreparedTokens = new Map<string, InstalledAppearance>()

export function createDemoElectronAPIOverrides(): Partial<ElectronAPI> {
  return {
    listAppearances: async () =>
      [...demoInstalledPacks.values()].map(({ id, name }) => ({ id, name })),
    getAppearance: async (id: string) => demoInstalledPacks.get(id) ?? null,
    removeAppearance: async (id: string) => {
      demoInstalledPacks.delete(id)
      return { success: true }
    },
    readFileBase64: async () => {
      const base64 = btoa(unescape(encodeURIComponent(DEMO_WALLPAPER_SVG)))
      return { base64, size: DEMO_WALLPAPER_SVG.length }
    },
    listOnlineAppearances: async query => {
      const kw = (query?.keyword ?? '').trim().toLowerCase()
      const items = kw
        ? DEMO_ONLINE_ITEMS.filter(
            item =>
              item.displayName.toLowerCase().includes(kw) ||
              item.description.toLowerCase().includes(kw) ||
              (item.tags ?? []).some(tag => tag.toLowerCase().includes(kw))
          )
        : DEMO_ONLINE_ITEMS
      return {
        success: true,
        items,
        pagination: { page: 1, pageSize: 48, total: items.length, hasNext: false },
      }
    },
    getOnlineAppearance: async (fileKey: string) => {
      const item = DEMO_ONLINE_ITEMS.find(entry => entry.fileKey === fileKey) ?? DEMO_ONLINE_ITEMS[0]
      return {
        success: true,
        item,
        versions: [
          {
            versionNo: item.publishedVersionNo ?? 1,
            fileSize: 286_720,
            sha256: 'demo-sha256-orbital-pack',
            changeNote: '适配亮暗主题对比度与半透明表面效果',
            createdAt: item.publishedAt,
            hasCover: true,
          },
        ],
      }
    },
    getOnlineAppearanceCover: async (fileKey: string) => ({
      success: true,
      dataUrl: DEMO_ONLINE_COVERS[fileKey] ?? DEMO_ONLINE_COVERS['orbital-obsidian'],
    }),
    prepareOnlineAppearance: async (fileKey: string, versionNo: number) => {
      const packId = `demo:${fileKey}`
      const existingPack =
        demoInstalledPacks.get(packId) ??
        DEMO_APPEARANCE_PACKS['demo:orbital-obsidian']
      const item = DEMO_ONLINE_ITEMS.find(entry => entry.fileKey === fileKey)
      const tryOnPack: InstalledAppearance = {
        ...existingPack,
        id: packId,
        name: item?.displayName ?? existingPack.name,
        description: item?.description ?? existingPack.description,
        previewUrl: DEMO_ONLINE_COVERS[fileKey] ?? existingPack.previewUrl,
      }
      const token = `demo-token-${fileKey}-${versionNo}`
      demoPreparedTokens.set(token, tryOnPack)
      const preview: OnlineAppearancePreview = {
        id: tryOnPack.id,
        name: tryOnPack.name,
        description: tryOnPack.description,
        mode: tryOnPack.mode,
        tokens: tryOnPack.tokens,
        previewUrl: tryOnPack.previewUrl,
        tryOnAppearance: tryOnPack,
        hasBundledMascot: false,
        precheck: {
          hasCustomMenuIcons: false,
          hasDefaultMenuIcon: false,
          menuIconCount: 0,
          hasBackground: Boolean(tryOnPack.backgroundUrl),
          hasCursors: false,
          hasMascot: false,
        },
      }
      return {
        success: true,
        token,
        fileKey,
        versionNo,
        fileSize: 286_720,
        sha256: 'demo-sha256-orbital-pack',
        appearance: preview,
        existing: demoInstalledPacks.has(packId)
          ? { id: packId, name: tryOnPack.name }
          : null,
      }
    },
    installOnlineAppearance: async (token: string) => {
      const pack =
        demoPreparedTokens.get(token) ?? DEMO_APPEARANCE_PACKS['demo:orbital-obsidian']
      demoInstalledPacks.set(pack.id, pack)
      return { success: true, appearance: pack }
    },
    discardOnlineAppearance: async (token: string) => {
      demoPreparedTokens.delete(token)
      return { success: true }
    },
  }
}

// ==================== 后端词表动态加载（复用仓库真实 res/i18n/*.json） ====================

const LOCALE_TO_RES_FILE: Record<string, string> = {
  'zh-CN': 'zh_CN.json',
  'zh-TW': 'zh_TW.json',
  'en-US': 'en.json',
  'ja-JP': 'ja.json',
  'de-DE': 'de_DE.json',
  'sv-SE': 'sv_SE.json',
}

const localeCache = new Map<string, Record<string, unknown>>()

function nestFlatMessages(flat: Record<string, string>): Record<string, unknown> {
  const root: Record<string, unknown> = {}
  for (const [fullKey, value] of Object.entries(flat)) {
    const parts = fullKey.split('.')
    let cursor: Record<string, unknown> = root
    for (let i = 0; i < parts.length - 1; i++) {
      const part = parts[i]
      if (!cursor[part] || typeof cursor[part] !== 'object') {
        cursor[part] = {}
      }
      cursor = cursor[part] as Record<string, unknown>
    }
    cursor[parts[parts.length - 1]] = value
  }
  return root
}

async function loadDemoLocaleMessages(
  locale: string,
  nativeFetch: typeof window.fetch
): Promise<Record<string, unknown>> {
  const cached = localeCache.get(locale)
  if (cached) return cached
  const file = LOCALE_TO_RES_FILE[locale] ?? 'zh_CN.json'
  try {
    const url = new URL(`../../../../res/i18n/${file}`, import.meta.url).href
    const res = await nativeFetch(url)
    if (res.ok) {
      const flat = (await res.json()) as Record<string, string>
      const nested = nestFlatMessages(flat)
      const wrapped = {
        core: (nested.core as Record<string, unknown>) ?? nested,
        plugins: {
          maa_adapter: { display_name: 'MAA 明日方舟专项' },
          bettergi_adapter: { display_name: 'BetterGI 原神专项' },
          hsr_adapter: { display_name: '星穹铁道专项' },
          mumu_adapter: { display_name: 'MuMu 模拟器 12' },
          ldplayer_adapter: { display_name: '雷电模拟器 9' },
          signflow: { display_name: 'SignFlow 游戏社区' },
        },
      }
      localeCache.set(locale, wrapped)
      return wrapped
    }
  } catch {
    // fallback below
  }
  return { core: {}, plugins: {} }
}

// ==================== 仿真业务状态（全模块真实数据） ====================

function todayOffset(daysAgo: number): string {
  const d = new Date()
  d.setDate(d.getDate() - daysAgo)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function createDemoState() {
  const d0 = todayOffset(0)
  const d1 = todayOffset(1)
  const d2 = todayOffset(2)

  const scripts: Record<string, any> = {
    'script-maa-01': {
      type: 'MAA',
      info: { name: 'MAA 明日方舟主力', path: 'D:/Games/MAA/MAA.exe' },
      Info: { Name: 'MAA 明日方舟主力', Path: 'D:/Games/MAA/MAA.exe' },
      Run: { ProxyTimesLimit: 3, TaskTimeout: 1800, RunTimesLimit: 0 },
      game: { target: 'game-mumu-01', device: '0' },
      ui: {
        sections: {
          info: { title: '基础信息' },
          run: { title: '运行与超时策略' },
          game: { title: '绑定模拟器与实例' },
          advanced: { title: '高级与日志选项' },
        },
        hints: {
          info: [
            { field: 'name', component: 'input', editable: true, description: '托管名称' },
            { field: 'path', component: 'path', editable: true, description: 'MAA 可执行文件路径' },
          ],
          run: [
            { field: 'proxy_limit', component: 'number', editable: true, description: '单次代理重试上限' },
            { field: 'timeout', component: 'number', editable: true, description: '任务硬超时（秒）' },
          ],
          advanced: [
            { field: 'auto_update', component: 'switch', editable: true, description: '启动前检查核心更新' },
            { field: 'debug_log', component: 'switch', editable: true, description: '保留完整调试日志' },
          ],
        },
      },
      values: {
        info: { name: 'MAA 明日方舟主力', path: 'D:/Games/MAA/MAA.exe' },
        run: { proxy_limit: 3, timeout: 1800 },
        advanced: { auto_update: true, debug_log: false },
      },
    },
    'script-bettergi-01': {
      type: 'BetterGI',
      info: { name: 'BetterGI 原神一条龙', path: 'D:/Games/BetterGI/BetterGI.exe' },
      Info: { Name: 'BetterGI 原神一条龙', Path: 'D:/Games/BetterGI/BetterGI.exe' },
      game: { target: 'game-ld-01', device: '0' },
      ui: {
        sections: {
          info: { title: '基础信息' },
          run: { title: '执行策略' },
          advanced: { title: '高级设置' },
        },
        hints: {
          info: [{ field: 'name', component: 'input', editable: true, description: '托管名称' }],
          run: [{ field: 'timeout', component: 'number', editable: true, description: '超时（秒）' }],
          advanced: [{ field: 'auto_update', component: 'switch', editable: true, description: '自动更新' }],
        },
      },
      values: {
        info: { name: 'BetterGI 原神一条龙' },
        run: { timeout: 2400 },
        advanced: { auto_update: true },
      },
    },
    'script-hsr-01': {
      type: 'HSR',
      info: { name: '星穹铁道日常托管', path: 'D:/Games/March7th/March7th.exe' },
      Info: { Name: '星穹铁道日常托管', Path: 'D:/Games/March7th/March7th.exe' },
      ui: {
        sections: {
          info: { title: '基础信息' },
          run: { title: '清体与委托' },
          advanced: { title: '异常处理' },
        },
        hints: {
          info: [{ field: 'name', component: 'input', editable: true, description: '托管名称' }],
          run: [{ field: 'timeout', component: 'number', editable: true, description: '超时（秒）' }],
          advanced: [{ field: 'auto_update', component: 'switch', editable: true, description: '自动更新' }],
        },
      },
      values: {
        info: { name: '星穹铁道日常托管' },
        run: { timeout: 1800 },
        advanced: { auto_update: true },
      },
    },
    'script-general-01': {
      type: 'General',
      Info: {
        Name: '通用每日签到脚本',
        RootPath: 'D:/Scripts/DailyCheckin',
        ScriptPath: 'D:/Scripts/DailyCheckin/run.bat',
        Arguments: '--quiet',
        LogPath: 'D:/Scripts/DailyCheckin/logs/latest.log',
        LogTimeFormat: '%Y-%m-%d %H:%M:%S',
        SuccessLog: 'ALL_DONE',
        ErrorLog: 'ERROR|FATAL',
        TrackProcessName: 'python.exe',
        TrackProcessExe: '',
        TrackProcessCmdline: '',
        IfTrackProcess: true,
        IfForceKillProcess: false,
      },
      Run: { ProxyTimesLimit: 2, TaskTimeout: 600, RunTimesLimit: 0 },
      Game: { Enabled: false, Type: 'Emulator', Path: '', Arguments: '', WaitTime: 30, IfForceClose: false },
      Update: { Enabled: false, IfAutoUpdate: false },
    },
  }

  const usersByScript: Record<string, Array<{ uid: string; data: any }>> = {
    'script-maa-01': [
      {
        uid: 'user-maa-01',
        data: {
          Info: { Name: '博士-官服主号', Id: '138****8821', Status: true, Mode: '简洁', Server: 'Official', RemainedDay: 18 },
          info: { name: '博士-官服主号', id: '138****8821', enabled: true },
          Data: { LastProxyDate: `${d0} 07:42:18`, ProxyTimes: 14, ErrorTimes: 0 },
        },
      },
      {
        uid: 'user-maa-02',
        data: {
          Info: { Name: '博士-B服小号', Id: 'bili_doc_02', Status: true, Mode: '简洁', Server: 'Bilibili', RemainedDay: 6 },
          info: { name: '博士-B服小号', id: 'bili_doc_02', enabled: true },
          Data: { LastProxyDate: `${d0} 07:55:04`, ProxyTimes: 11, ErrorTimes: 1 },
        },
      },
    ],
    'script-bettergi-01': [
      {
        uid: 'user-gi-01',
        data: {
          Info: { Name: '旅行者-天空岛', Id: '10086****', Status: true, Mode: '简洁' },
          info: { name: '旅行者-天空岛', id: '10086****', enabled: true },
          Data: { LastProxyDate: `${d0} 08:12:40`, ProxyTimes: 9, ErrorTimes: 0 },
        },
      },
      {
        uid: 'user-gi-02',
        data: {
          Info: { Name: '旅行者-世界树', Id: '50012****', Status: false, Mode: '简洁' },
          info: { name: '旅行者-世界树', id: '50012****', enabled: false },
          Data: { LastProxyDate: `${d1} 21:18:05`, ProxyTimes: 4, ErrorTimes: 0 },
        },
      },
    ],
    'script-hsr-01': [
      {
        uid: 'user-hsr-01',
        data: {
          Info: { Name: '开拓者-星穹官服', Id: '10492****', Status: true, Mode: '简洁' },
          info: { name: '开拓者-星穹官服', id: '10492****', enabled: true },
          Data: { LastProxyDate: `${d0} 08:25:11`, ProxyTimes: 12, ErrorTimes: 0 },
        },
      },
      {
        uid: 'user-hsr-02',
        data: {
          Info: { Name: '开拓者-B服', Id: '50188****', Status: true, Mode: '简洁' },
          info: { name: '开拓者-B服', id: '50188****', enabled: true },
          Data: { LastProxyDate: `${d1} 22:09:44`, ProxyTimes: 7, ErrorTimes: 1 },
        },
      },
    ],
    'script-general-01': [
      {
        uid: 'user-gen-01',
        data: {
          Info: { Name: '通用签到账号', Status: true, Notes: '每日凌晨自动触发', PlanId: '' },
          Data: { LastProxyDate: `${d0} 06:02:10`, ProxyTimes: 21, ErrorTimes: 0 },
          Notify: { Enabled: false },
        },
      },
    ],
  }

  const plans: Record<string, any> = {
    'plan-demo-01': {
      type: 'UniversalPlanConfig',
      Info: { Name: '日常刷图轮换计划', Mode: 'Weekly', RotateDays: 3 },
      ALL: { Stage: '1-7', Medicine: 0, Stone: 0 },
      Monday: { Stage: '1-7', Medicine: 0 },
      Tuesday: { Stage: 'CE-6', Medicine: 1 },
      Wednesday: { Stage: 'AP-5', Medicine: 0 },
      Thursday: { Stage: 'CA-5', Medicine: 0 },
      Friday: { Stage: '1-7', Medicine: 0 },
      Saturday: { Stage: 'CE-6', Medicine: 2 },
      Sunday: { Stage: 'LS-6', Medicine: 1 },
    },
    'plan-demo-02': {
      type: 'UniversalPlanConfig',
      Info: { Name: '周末肉鸽与资源清扫', Mode: 'Rotate', RotateDays: 3 },
      ALL: { Stage: 'LS-6', Medicine: 0 },
    },
  }

  const queues: Record<string, any> = {
    'queue-demo-01': {
      Info: {
        Name: '晨间日常全自动队列',
        TimeEnabled: true,
        CycleEnabled: false,
        StartUpEnabled: false,
        AfterAccomplish: 'NoAction',
        IfScriptBeforeTask: false,
        ScriptBeforeTask: '',
        IfScriptAfterTask: false,
        ScriptAfterTask: '',
      },
      Cycle: { Interval: 60 },
    },
    'queue-demo-02': {
      Info: {
        Name: '夜间清体补给队列',
        TimeEnabled: true,
        CycleEnabled: false,
        StartUpEnabled: false,
        AfterAccomplish: 'Sleep',
        IfScriptBeforeTask: false,
        ScriptBeforeTask: '',
        IfScriptAfterTask: false,
        ScriptAfterTask: '',
      },
      Cycle: { Interval: 120 },
    },
  }

  const queueItems: Record<string, Array<{ uid: string; Info: { ScriptId: string; UserIds: string[] } }>> = {
    'queue-demo-01': [
      { uid: 'qi-01', Info: { ScriptId: 'script-maa-01', UserIds: ['user-maa-01', 'user-maa-02'] } },
      { uid: 'qi-02', Info: { ScriptId: 'script-hsr-01', UserIds: ['user-hsr-01'] } },
      { uid: 'qi-03', Info: { ScriptId: 'script-bettergi-01', UserIds: ['user-gi-01'] } },
    ],
    'queue-demo-02': [
      { uid: 'qi-04', Info: { ScriptId: 'script-maa-01', UserIds: ['user-maa-01'] } },
      { uid: 'qi-05', Info: { ScriptId: 'script-general-01', UserIds: ['user-gen-01'] } },
    ],
  }

  const queueTimes: Record<string, Array<{ uid: string; Info: { Enabled: boolean; Time: string; Days: string[] } }>> = {
    'queue-demo-01': [
      {
        uid: 'qt-01',
        Info: {
          Enabled: true,
          Time: '07:30:00',
          Days: ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'],
        },
      },
      {
        uid: 'qt-02',
        Info: {
          Enabled: true,
          Time: '09:00:00',
          Days: ['Saturday', 'Sunday'],
        },
      },
    ],
    'queue-demo-02': [
      {
        uid: 'qt-03',
        Info: {
          Enabled: true,
          Time: '23:30:00',
          Days: ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'],
        },
      },
    ],
  }

  const gamesOrder = [
    { uid: 'game-mumu-01', type: 'MuMuConfig' },
    { uid: 'game-ld-01', type: 'LDPlayerConfig' },
  ]
  const gamesData: Record<string, any> = {
    'game-mumu-01': {
      info: {
        name: 'MuMu 模拟器 12',
        path: 'D:/Program Files/Netease/MuMuPlayer-12.0/shell/MuMuManager.exe',
      },
      devices: {
        order: [{ uid: 'mumu-dev-0' }, { uid: 'mumu-dev-1' }],
        data: {
          'mumu-dev-0': {
            info: { name: '明日方舟主力 #0', adb_address: '127.0.0.1:16384', status: 0, index: 0 },
          },
          'mumu-dev-1': {
            info: { name: '星穹铁道备用 #1', adb_address: '127.0.0.1:16416', status: 1, index: 1 },
          },
        },
      },
      ui: { tag: { text: '稳定模式', color: 'green' } },
    },
    'game-ld-01': {
      info: { name: '雷电模拟器 9', path: 'D:/leidian/LDPlayer9/ldconsole.exe' },
      devices: {
        order: [{ uid: 'ld-dev-0' }],
        data: {
          'ld-dev-0': {
            info: { name: '原神日常实例 #0', adb_address: '127.0.0.1:5555', status: 0, index: 0 },
          },
        },
      },
      ui: { tag: { text: '在线', color: 'blue' } },
    },
  }

  let runningTaskActive = true
  const demoRunLog = [
    `[${d0} 07:30:02.114] [INFO] 调度引擎已启动队列：晨间日常全自动队列 (task-demo-run-01)`,
    `[${d0} 07:30:03.480] [INFO] 连接目标设备：MuMu 模拟器 12 · 明日方舟主力 #0 (127.0.0.1:16384)`,
    `[${d0} 07:30:05.902] [SUCCESS] ADB 握手成功，屏幕分辨率 1280x720@60fps`,
    `[${d0} 07:30:08.210] [INFO] 启动托管：MAA 明日方舟主力 -> 账号 [博士-官服主号]`,
    `[${d0} 07:32:41.655] [INFO] 关卡 1-7 代理作战完成 ×6，掉落：固源岩 ×8、固源岩组 ×2`,
    `[${d0} 07:34:12.019] [SUCCESS] 账号 [博士-官服主号] 全部日常任务完成（耗时 4m04s）`,
    `[${d0} 07:34:15.320] [INFO] 切换至下一账号：MAA 明日方舟主力 -> [博士-B服小号]`,
    `[${d0} 07:34:28.804] [INFO] 基建换班进行中：贸易站 3/3、制造站 4/4、发电站 2/2`,
    `[${d0} 07:34:42.510] [WARN] 公招第 3 槽出现高资词条「资深干员」，已自动暂停该槽位并推送通知`,
    `[${d0} 07:34:49.118] [INFO] 正在执行剿灭代理与理智清扫（剩余理智 96/135）...`,
  ].join('\n')

  const getRuntimeTasks = () => {
    if (!runningTaskActive) return []
    return [
      {
        taskId: 'task-demo-run-01',
        targetId: 'queue-demo-01',
        mode: 'AutoProxy',
        scriptId: 'script-maa-01',
        userId: 'user-maa-02',
        stopping: false,
        trigger: 'manual',
        scripts: [
          { scriptId: 'script-maa-01', scriptType: 'MAA' },
          { scriptId: 'script-hsr-01', scriptType: 'HSR' },
        ],
        log: demoRunLog,
        logSeq: 10,
        logFirstLine: 1,
        task: {
          info: { name: '晨间日常全自动队列', mode: 'AutoProxy', trigger: 'manual' },
          current: { index: 'run-script-1', log: demoRunLog, prefetch: null },
          scripts: {
            order: [{ uid: 'run-script-1' }, { uid: 'run-script-2' }],
            data: {
              'run-script-1': {
                info: { script_id: 'script-maa-01', name: 'MAA 明日方舟主力', status: '运行中' },
                current: { index: 'run-user-2' },
                users: {
                  order: [{ uid: 'run-user-1' }, { uid: 'run-user-2' }],
                  data: {
                    'run-user-1': { info: { user_id: 'user-maa-01', name: '博士-官服主号', status: '完成' } },
                    'run-user-2': { info: { user_id: 'user-maa-02', name: '博士-B服小号', status: '运行中' } },
                  },
                },
              },
              'run-script-2': {
                info: { script_id: 'script-hsr-01', name: '星穹铁道日常托管', status: '等待' },
                current: { index: null },
                users: {
                  order: [{ uid: 'run-user-3' }],
                  data: {
                    'run-user-3': { info: { user_id: 'user-hsr-01', name: '开拓者-星穹官服', status: '等待' } },
                  },
                },
              },
            },
          },
        },
      },
    ]
  }

  const historyBuckets: Record<string, Record<string, any>> = {
    [d0]: {
      '博士-官服主号': {
        index: [
          {
            id: 'hist-01',
            time: `${d0} 07:34:12`,
            status: 'success',
            message: '日常清体 + 基建 + 公招完成',
            script_name: 'MAA 明日方舟主力',
            storage_error_count: 0,
          },
          {
            id: 'hist-02',
            time: `${d0} 06:05:18`,
            status: 'success',
            message: '凌晨信用商店采购完成',
            script_name: 'MAA 明日方舟主力',
            storage_error_count: 0,
          },
        ],
        data: {
          recruit_statistics: { '4': 3, '5': 1, '3': 4 },
          drop_statistics: {
            '1-7': { 固源岩: 12, 固源岩组: 3, 龙门币: 3600 },
            'CE-6': { 龙门币: 30000 },
          },
        },
        aggregate_errors: [],
      },
      '开拓者-B服': {
        index: [
          {
            id: 'hist-03',
            time: `${d0} 08:25:11`,
            status: 'success',
            message: '拟造花萼清体与每日实训完成',
            script_name: '星穹铁道日常托管',
            storage_error_count: 0,
          },
          {
            id: 'hist-04',
            time: `${d0} 07:58:02`,
            status: 'error',
            message: '网络波动导致登录校验超时（已自动重试成功）',
            script_name: '星穹铁道日常托管',
            storage_error_count: 1,
          },
        ],
        data: {
          drop_statistics: {
            拟造花萼: { 漫游指南: 18, 信用点: 24000 },
          },
        },
        aggregate_errors: [],
      },
    },
    [d1]: {
      '旅行者-天空岛': {
        index: [
          {
            id: 'hist-05',
            time: `${d1} 21:18:05`,
            status: 'success',
            message: '每日委托、树脂浓缩与探索派遣完成',
            script_name: 'BetterGI 原神一条龙',
            storage_error_count: 0,
          },
        ],
        data: {},
        aggregate_errors: [],
      },
    },
    [d2]: {
      '博士-官服主号': {
        index: [
          {
            id: 'hist-06',
            time: `${d2} 07:40:00`,
            status: 'success',
            message: '剿灭全清 + 基建换班完成',
            script_name: 'MAA 明日方舟主力',
            storage_error_count: 0,
          },
        ],
        data: {
          recruit_statistics: { '4': 2, '3': 3 },
        },
        aggregate_errors: [],
      },
    },
  }

  let settingsData: Record<string, any> = {
    Start: { IfSelfStart: false, IfMinimizeDirectly: false, IfAutoMinimize: false },
    Function: {
      IfAgreeBilibili: true,
      IfSkipMumuSplashAds: true,
      IfSilence: false,
      HistoryRetentionTime: 30,
      HistoryOrder: 'desc',
      IfEnableTelemetry: false,
    },
    Update: { IfAutoUpdate: true, Source: 'GitHub', ProxyAddress: '', MirrorChyanCdk: '' },
    Notify: {
      SendTaskResultTime: 'Any',
      IfSendStatistic: true,
      IfSendSixStar: true,
      IfPushPlyer: true,
      IfServerChan: true,
      ServerChanKey: 'SCT-DEMO-****',
      IfBark: false,
      IfSMTP: false,
      IfOpenClawQQ: false,
    },
    Voice: { Enabled: false, Type: 'simple' },
  }

  let powerAction = 'NoAction'

  return {
    d0,
    d1,
    d2,
    scripts,
    usersByScript,
    plans,
    queues,
    queueItems,
    queueTimes,
    gamesOrder,
    gamesData,
    historyBuckets,
    get settingsData() {
      return settingsData
    },
    set settingsData(v) {
      settingsData = v
    },
    get powerAction() {
      return powerAction
    },
    set powerAction(v) {
      powerAction = v
    },
    get runningTaskActive() {
      return runningTaskActive
    },
    set runningTaskActive(v) {
      runningTaskActive = v
    },
    getRuntimeTasks,
    demoRunLog,
  }
}

// ==================== Mock WebSocket（消除后端断连通知与卫星转圈） ====================

function installMockWebSocket(): void {
  const NativeWebSocket = window.WebSocket
  class DemoWebSocket extends EventTarget {
    static readonly CONNECTING = 0
    static readonly OPEN = 1
    static readonly CLOSING = 2
    static readonly CLOSED = 3
    readonly CONNECTING = 0
    readonly OPEN = 1
    readonly CLOSING = 2
    readonly CLOSED = 3

    url: string
    readyState = 0
    protocol = ''
    extensions = ''
    bufferedAmount = 0
    binaryType: BinaryType = 'blob'

    onopen: ((this: WebSocket, ev: Event) => unknown) | null = null
    onmessage: ((this: WebSocket, ev: MessageEvent) => unknown) | null = null
    onerror: ((this: WebSocket, ev: Event) => unknown) | null = null
    onclose: ((this: WebSocket, ev: CloseEvent) => unknown) | null = null

    constructor(url: string | URL, _protocols?: string | string[]) {
      super()
      this.url = String(url)
      window.setTimeout(() => {
        if (this.readyState !== 0) return
        this.readyState = 1
        const ev = new Event('open')
        this.onopen?.call(this as unknown as WebSocket, ev)
        this.dispatchEvent(ev)
      }, 20)
    }

    send(_data: string | ArrayBufferLike | Blob | ArrayBufferView): void {
      // no-op in demo mode
    }

    close(code = 1000, reason = ''): void {
      if (this.readyState === 3) return
      this.readyState = 3
      const ev = new CloseEvent('close', { code, reason, wasClean: true })
      this.onclose?.call(this as unknown as WebSocket, ev)
      this.dispatchEvent(ev)
    }
  }

  ;(window as unknown as { WebSocket: typeof WebSocket }).WebSocket = new Proxy(NativeWebSocket, {
    construct(target, args: [string | URL, (string | string[])?]) {
      const url = String(args[0] ?? '')
      if (url.includes('/api/core/ws')) {
        return new DemoWebSocket(url, args[1]) as unknown as WebSocket
      }
      return new target(...args)
    },
  })
}

// ==================== 安装完整 ?demo=1 仿真拦截器 ====================

let installed = false

export function installBrowserDemoMock(): void {
  if (installed || !isBrowserDemoMode()) return
  installed = true

  const state = createDemoState()
  const nativeFetch = window.fetch.bind(window)
  installMockWebSocket()

  // 拦截 fetch 的 /api/core/ws_meta 与外部活动请求
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    if (url.includes('/api/core/ws_meta')) {
      return new Response(
        JSON.stringify({
          devMode: true,
          wsPath: '/api/core/ws',
          hostUtcOffsetMinutes: 480,
          supervised: false,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      )
    }
    return nativeFetch(input, init)
  }

  const ok = <T>(config: InternalAxiosRequestConfig, data: T): AxiosResponse<T> => ({
    data,
    status: 200,
    statusText: 'OK',
    headers: { 'content-type': 'application/json' },
    config,
  })

  const parseBody = (config: InternalAxiosRequestConfig): Record<string, any> => {
    if (!config.data) return {}
    if (typeof config.data === 'string') {
      try {
        return JSON.parse(config.data)
      } catch {
        return {}
      }
    }
    return config.data as Record<string, any>
  }

  const previousAdapter = axios.defaults.adapter
  const demoAdapter: AxiosAdapter = async config => {
    const rawUrl = config.url ?? ''
    let pathname = rawUrl
    let searchParams = new URLSearchParams()
    try {
      const parsed = new URL(rawUrl, 'http://127.0.0.1:36164')
      pathname = parsed.pathname
      searchParams = parsed.searchParams
    } catch {
      // keep rawUrl
    }

    if (!pathname.startsWith('/api/')) {
      if (typeof previousAdapter === 'function') return previousAdapter(config)
      return ok(config, {})
    }

    const body = parseBody(config)

    // 1. 词表与核心健康
    if (pathname === '/api/core/health') return ok(config, { status: 'ok' })
    if (pathname === '/api/core/ws_meta') {
      return ok(config, { devMode: true, wsPath: '/api/core/ws', hostUtcOffsetMinutes: 480 })
    }
    if (pathname === '/api/i18n/locales') {
      return ok(config, {
        code: 200,
        status: 'success',
        message: 'ok',
        data: {
          available: ['zh-CN', 'zh-TW', 'en-US', 'ja-JP', 'de-DE', 'sv-SE'],
          revision: 'demo-2026',
        },
      })
    }
    if (pathname === '/api/i18n/messages') {
      const locale = searchParams.get('locale') ?? config.params?.locale ?? 'zh-CN'
      const messages = await loadDemoLocaleMessages(String(locale), nativeFetch)
      return ok(config, {
        code: 200,
        status: 'success',
        message: 'ok',
        data: { locale, revision: 'demo-2026', messages },
      })
    }
    if (pathname === '/api/background_tasks/get') {
      return ok(config, { code: 200, status: 'success', data: [] })
    }

    // 2. 首页概览、公告、活动与下拉
    if (pathname === '/api/info/version') {
      return ok(config, { code: 200, status: 'success', data: { version: '5.10.0-demo', branch: 'dev' } })
    }
    if (pathname === '/api/info/notice/get') {
      return ok(config, {
        code: 200,
        status: 'success',
        if_need_show: false,
        data: {
          title: 'AUTO-MAS 前端演示模式',
          content: '当前运行于前端仿真演示模式（?demo=1），已载入完整脚本、计划、设备、调度与历史数据。',
        },
      })
    }
    if (pathname === '/api/info/notice/confirm') return ok(config, { code: 200, status: 'success' })
    if (pathname === '/api/info/get/overview') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: {
          Stage: {
            Resource: [
              { Name: '货物运送 (CE-6)', Available: true },
              { Name: '战术演习 (LS-6)', Available: true },
              { Name: '粉碎防御 (AP-5)', Available: true },
            ],
          },
          Proxy: {
            '博士-官服主号': { LastProxyDate: `${state.d0} 07:34:12`, ProxyTimes: 14, ErrorTimes: 0, ErrorInfo: {} },
            '开拓者-星穹官服': { LastProxyDate: `${state.d0} 08:25:11`, ProxyTimes: 12, ErrorTimes: 0, ErrorInfo: {} },
            '旅行者-天空岛': { LastProxyDate: `${state.d1} 21:18:05`, ProxyTimes: 9, ErrorTimes: 0, ErrorInfo: {} },
          },
        },
      })
    }
    if (pathname === '/api/info/home/resource-stages') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: [
          { Name: '货物运送 (CE-6)', Available: true },
          { Name: '战术演习 (LS-6)', Available: true },
        ],
      })
    }
    if (pathname === '/api/info/scripts/status') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: {
          'script-maa-01': { status: 'running', total: 2, completed: 1, failed: 0 },
          'script-hsr-01': { status: 'success', total: 2, completed: 2, failed: 0 },
          'script-bettergi-01': { status: 'success', total: 2, completed: 1, failed: 0 },
          'script-general-01': { status: 'success', total: 1, completed: 1, failed: 0 },
        },
      })
    }
    if (pathname === '/api/info/combox/script') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: [
          ...Object.entries(state.queues).map(([uid, q]) => ({ value: uid, label: `[队列] ${q.Info.Name}` })),
          ...Object.entries(state.scripts).map(([uid, s]) => ({ value: uid, label: s.Info?.Name ?? s.info?.name ?? uid })),
        ],
      })
    }
    if (pathname === '/api/info/combox/plan') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: Object.entries(state.plans).map(([uid, p]) => ({ value: uid, label: p.Info.Name })),
      })
    }
    if (pathname === '/api/info/activity/completions') {
      return ok(config, { code: 200, status: 'success', data: {} })
    }
    if (
      pathname === '/api/info/arknights/activity' ||
      pathname === '/api/info/bluearchive/activity' ||
      pathname === '/api/info/stella/activity' ||
      pathname === '/api/info/azurlane/activity'
    ) {
      return ok(config, {
        code: 200,
        status: 'success',
        data: {
          Available: true,
          Stale: false,
          Message: '',
          version: '2026.04',
          versionName: '演示活动周期',
          startTime: `${state.d2} 10:00:00`,
          endTime: `${todayOffset(-10)} 03:59:59`,
          activities: [
            {
              name: '限时资源双倍补给',
              description: '仿真活动数据：所有日常与资源关卡已同步至计划表。',
              startTime: `${state.d2} 10:00:00`,
              endTime: `${todayOffset(-7)} 03:59:59`,
              kind: 'Event',
            },
          ],
        },
      })
    }

    // 3. 插件注册表、市场与选项
    if (pathname === '/api/plugin_registry/get') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: {
          maa_adapter: {
            pluginName: 'maa_adapter',
            enabled: true,
            info: { version: '1.8.2', displayName: 'MAA 专项', author: 'AUTO-MAS Team', description: '明日方舟 MAA 托管适配插件' },
            providedScript: { scriptKey: 'MAA', displayName: 'MAA 明日方舟', activityGame: 'arknights', configActions: ['config', 'view'] },
          },
          bettergi_adapter: {
            pluginName: 'bettergi_adapter',
            enabled: true,
            info: { version: '1.5.0', displayName: 'BetterGI 专项', author: 'AUTO-MAS Team', description: '原神 BetterGI 自动化托管适配' },
            providedScript: { scriptKey: 'BetterGI', displayName: 'BetterGI 原神', activityGame: 'genshin', configActions: ['config'] },
          },
          hsr_adapter: {
            pluginName: 'hsr_adapter',
            enabled: true,
            info: { version: '1.4.1', displayName: '星穹铁道专项', author: 'AUTO-MAS Team', description: '崩坏：星穹铁道托管适配' },
            providedScript: { scriptKey: 'HSR', displayName: '星穹铁道', activityGame: 'starrail', configActions: ['config'] },
          },
          mumu_adapter: {
            pluginName: 'mumu_adapter',
            enabled: true,
            info: { version: '1.3.0', displayName: 'MuMu 模拟器适配', author: 'AUTO-MAS Team', description: 'MuMu 12 多开实例管理与稳定模式' },
          },
          signflow: {
            pluginName: 'signflow',
            enabled: true,
            info: { version: '1.2.0', displayName: 'SignFlow 游戏社区', author: 'AUTO-MAS Team', description: '森空岛 / 米游社每日签到与便笺工具' },
          },
        },
      })
    }
    if (pathname === '/api/plugin/list') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: [
          { pluginName: 'maa_adapter', displayName: 'MAA 专项', version: '1.8.2', enabled: true, status: 'loaded', origin: 'official', description: '明日方舟 MAA 托管适配插件' },
          { pluginName: 'bettergi_adapter', displayName: 'BetterGI 专项', version: '1.5.0', enabled: true, status: 'loaded', origin: 'official', description: '原神 BetterGI 自动化托管适配' },
          { pluginName: 'hsr_adapter', displayName: '星穹铁道专项', version: '1.4.1', enabled: true, status: 'loaded', origin: 'official', description: '崩坏：星穹铁道托管适配' },
          { pluginName: 'mumu_adapter', displayName: 'MuMu 模拟器适配', version: '1.3.0', enabled: true, status: 'loaded', origin: 'official', description: 'MuMu 12 实例启动与保活控制' },
          { pluginName: 'signflow', displayName: 'SignFlow 游戏社区', version: '1.2.0', enabled: true, status: 'loaded', origin: 'official', description: '游戏社区自动签到与实时便笺' },
        ],
      })
    }
    if (pathname === '/api/plugin_catalog/get' || pathname === '/api/plugin_catalog/refresh') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: {
          plugins: [
            { pluginName: 'maa_adapter', displayName: 'MAA 专项', latestVersion: '1.8.2', description: '明日方舟 MAA 官方托管适配器', category: 'script', tags: ['明日方舟', '官方'] },
            { pluginName: 'bettergi_adapter', displayName: 'BetterGI 专项', latestVersion: '1.5.0', description: '原神 BetterGI 官方托管适配器', category: 'script', tags: ['原神', '官方'] },
            { pluginName: 'obs_replay', displayName: 'OBS 失败回放', latestVersion: '1.1.0', description: '任务异常时自动截取 OBS 回放片段并归档至历史记录', category: 'tool', tags: ['录屏', '排障'] },
          ],
        },
      })
    }
    if (pathname === '/api/plugin/options/games') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: Object.entries(state.gamesData).map(([uid, g]) => ({ value: uid, label: g.info.name })),
      })
    }
    if (pathname === '/api/plugin/options/devices') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: [
          { value: '0', label: '明日方舟主力 #0 (127.0.0.1:16384)' },
          { value: '1', label: '星穹铁道备用 #1 (127.0.0.1:16416)' },
        ],
      })
    }
    if (pathname === '/api/plugin/options/plans') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: Object.entries(state.plans).map(([uid, p]) => ({ value: uid, label: p.Info.Name })),
      })
    }

    // 4. 托管脚本、账号与 Webhook
    if (pathname === '/api/scripts/types') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: ['General', 'MAA', 'BetterGI', 'HSR'],
      })
    }
    if (pathname === '/api/scripts/lock') {
      return ok(config, { code: 200, status: 'success', data: { locked: false } })
    }
    if (pathname === '/api/scripts/get') {
      const targetId = body.scriptId as string | undefined
      if (targetId && state.scripts[targetId]) {
        const sc = state.scripts[targetId]
        return ok(config, {
          code: 200,
          status: 'success',
          index: [{ uid: targetId, type: sc.type }],
          data: { [targetId]: sc },
          uiSources: [],
        })
      }
      return ok(config, {
        code: 200,
        status: 'success',
        index: Object.entries(state.scripts).map(([uid, s]) => ({ uid, type: s.type })),
        data: state.scripts,
        uiSources: [],
      })
    }
    if (pathname === '/api/scripts/user/get') {
      const sid = body.scriptId as string
      const uid = body.userId as string | undefined
      const list = state.usersByScript[sid] ?? []
      const filtered = uid ? list.filter(item => item.uid === uid) : list
      const data: Record<string, any> = {}
      for (const item of filtered) data[item.uid] = item.data
      return ok(config, {
        code: 200,
        status: 'success',
        index: filtered.map(item => ({ uid: item.uid, type: `${state.scripts[sid]?.type ?? 'General'}User` })),
        data,
        uiSources: [],
      })
    }
    if (pathname === '/api/scripts/update' || pathname === '/api/scripts/user/update') {
      return ok(config, { code: 200, status: 'success', message: 'saved' })
    }
    if (pathname === '/api/scripts/webhook/get' || pathname === '/api/setting/webhook/get') {
      return ok(config, {
        code: 200,
        status: 'success',
        index: [{ uid: 'wh-demo-01', type: 'Webhook' }],
        data: {
          'wh-demo-01': {
            Info: { Name: '飞书调度群通知', Url: 'https://open.feishu.cn/open-apis/bot/v2/hook/demo', Enabled: true, Method: 'POST' },
          },
        },
      })
    }
    if (pathname === '/api/scripts/backup/list') {
      return ok(config, { code: 200, status: 'success', data: [] })
    }
    if (pathname === '/api/scripts/creation/project-sources') {
      return ok(config, { code: 200, status: 'success', data: [] })
    }

    // 5. 计划管理
    if (pathname === '/api/plan/get') {
      return ok(config, {
        code: 200,
        status: 'success',
        index: Object.entries(state.plans).map(([uid, p]) => ({ uid, type: p.type })),
        data: state.plans,
      })
    }
    if (pathname === '/api/plan/universal-state') {
      return ok(config, { code: 200, status: 'success', data: { currentDay: 'Monday' } })
    }
    if (pathname === '/api/plan/update') {
      const pid = body.planId as string
      if (pid && state.plans[pid] && body.data?.Info) {
        state.plans[pid].Info = { ...state.plans[pid].Info, ...body.data.Info }
      }
      return ok(config, { code: 200, status: 'success', message: 'ok' })
    }
    if (pathname === '/api/plan/add') {
      const uid = `plan-demo-${Date.now()}`
      state.plans[uid] = {
        type: 'UniversalPlanConfig',
        Info: { Name: '新建周计划', Mode: 'Weekly', RotateDays: 3 },
      }
      return ok(config, { code: 200, status: 'success', planId: uid })
    }

    // 6. 游戏/模拟器管理 (/games)
    if (pathname === '/api/games/types') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: [
          { type: 'mumu', configType: 'MuMuConfig', pluginName: 'mumu_adapter', name: 'MuMu 模拟器 12', kind: 'emulator' },
          { type: 'ldplayer', configType: 'LDPlayerConfig', pluginName: 'ldplayer_adapter', name: '雷电模拟器 9', kind: 'emulator' },
        ],
      })
    }
    if (pathname === '/api/games/get') {
      return ok(config, {
        code: 200,
        status: 'success',
        order: state.gamesOrder,
        data: state.gamesData,
      })
    }
    if (pathname === '/api/games/search') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: {
          'found-mumu-3': {
            name: 'MuMu 模拟器 12 (检测到新实例)',
            path: 'D:/Program Files/Netease/MuMuPlayer-12.0/shell/MuMuManager.exe',
          },
        },
      })
    }
    if (pathname === '/api/games/binding/options') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: state.gamesOrder.map(o => ({ uid: o.uid, name: state.gamesData[o.uid]?.info?.name ?? o.uid })),
      })
    }
    if (pathname === '/api/games/settings/get' || pathname === '/api/games/settings/update') {
      return ok(config, { code: 200, status: 'success', data: {} })
    }

    // 7. 调度队列 (/queue)
    if (pathname === '/api/queue/get') {
      return ok(config, {
        code: 200,
        status: 'success',
        index: Object.keys(state.queues).map(uid => ({ uid, type: 'QueueConfig' })),
        data: state.queues,
      })
    }
    if (pathname === '/api/queue/update') {
      const qid = body.queueId as string
      if (qid && state.queues[qid] && body.data?.Info) {
        state.queues[qid].Info = { ...state.queues[qid].Info, ...body.data.Info }
      }
      return ok(config, { code: 200, status: 'success' })
    }
    if (pathname === '/api/queue/item/get') {
      const qid = body.queueId as string
      const items = state.queueItems[qid] ?? []
      const data: Record<string, any> = {}
      items.forEach(item => (data[item.uid] = { Info: item.Info }))
      return ok(config, {
        code: 200,
        status: 'success',
        index: items.map(item => ({ uid: item.uid, type: 'QueueItem' })),
        data,
      })
    }
    if (pathname === '/api/queue/time/get') {
      const qid = body.queueId as string
      const items = state.queueTimes[qid] ?? []
      const data: Record<string, any> = {}
      items.forEach(item => (data[item.uid] = { Info: item.Info }))
      return ok(config, {
        code: 200,
        status: 'success',
        index: items.map(item => ({ uid: item.uid, type: 'TimeSet' })),
        data,
      })
    }
    if (pathname === '/api/queue/time/add') {
      const qid = body.queueId as string
      const id = `qt-${Date.now()}`
      state.queueTimes[qid] = state.queueTimes[qid] ?? []
      state.queueTimes[qid].push({
        uid: id,
        Info: { Enabled: true, Time: '12:00:00', Days: ['Monday', 'Wednesday', 'Friday'] },
      })
      return ok(config, { code: 200, status: 'success', timeSetId: id })
    }
    if (pathname === '/api/queue/time/delete') {
      const qid = body.queueId as string
      const tid = body.timeSetId as string
      if (state.queueTimes[qid]) {
        state.queueTimes[qid] = state.queueTimes[qid].filter(t => t.uid !== tid)
      }
      return ok(config, { code: 200, status: 'success' })
    }
    if (pathname.startsWith('/api/queue/')) {
      return ok(config, { code: 200, status: 'success', queueId: `queue-${Date.now()}`, queueItemId: `qi-${Date.now()}` })
    }

    // 8. 调度中心 (/scheduler)
    if (pathname === '/api/dispatch/get/power') {
      return ok(config, { code: 200, status: 'success', signal: state.powerAction })
    }
    if (pathname === '/api/dispatch/set/power') {
      state.powerAction = body.signal ?? 'NoAction'
      return ok(config, { code: 200, status: 'success' })
    }
    if (pathname === '/api/dispatch/power/countdown-snapshot') {
      return ok(config, { code: 200, status: 'success', active: false, operation: null, remaining: 0 })
    }
    if (pathname === '/api/dispatch/runtime-snapshot') {
      return ok(config, { code: 200, status: 'success', tasks: state.getRuntimeTasks() })
    }
    if (pathname === '/api/dispatch/finished-snapshot') {
      return ok(config, { code: 200, status: 'success', tasks: [] })
    }
    if (pathname === '/api/dispatch/start') {
      state.runningTaskActive = true
      return ok(config, { code: 200, status: 'success', taskId: 'task-demo-run-01' })
    }
    if (pathname === '/api/dispatch/stop') {
      state.runningTaskActive = false
      return ok(config, { code: 200, status: 'success' })
    }

    // 9. 历史记录 (/history)
    if (pathname === '/api/history/search') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: state.historyBuckets,
      })
    }
    if (pathname === '/api/history/detail') {
      const recordId = body.record_id ?? body.recordId ?? 'hist-01'
      return ok(config, {
        code: 200,
        status: 'success',
        data: {
          id: recordId,
          log_available: true,
          log_unavailable_reason: null,
          log_content: state.demoRunLog,
          data: {
            recruit_statistics: { '4': 3, '5': 1, '3': 4 },
            drop_statistics: {
              '1-7': { 固源岩: 12, 固源岩组: 3, 龙门币: 3600 },
              'CE-6': { 龙门币: 30000 },
            },
          },
          attachments: [
            {
              id: 'att-demo-01',
              name: '公招资深干员截图.png',
              kind: 'image',
              size: 148200,
              mime: 'image/png',
            },
          ],
          storage_errors: [],
        },
      })
    }

    // 10. 工具 (/tools)
    if (pathname === '/api/tool_config/list') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: [
          {
            pluginId: 'signflow',
            configUid: 'tool-signflow-01',
            title: 'SignFlow 游戏社区签到',
            tag: { text: '演示就绪', color: 'blue' },
          },
        ],
      })
    }
    if (pathname === '/api/tool_config/get') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: {
          uid: 'tool-signflow-01',
          values: {
            general: { enabled: true, sign_time: '08:00', notify_on_success: true },
          },
          ui: {
            sections: {
              general: { title: '社区自动签到策略' },
            },
            hints: {
              general: [
                { field: 'enabled', component: 'switch', editable: true, description: '启用每日森空岛 / 米游社自动签到' },
                { field: 'sign_time', component: 'input', editable: true, description: '每日触发时间（HH:mm）' },
                { field: 'notify_on_success', component: 'switch', editable: true, description: '签到完成后推送摘要通知' },
              ],
            },
          },
        },
      })
    }

    // 11. 设置与通知渠道 (/settings)
    if (pathname === '/api/setting/get') {
      return ok(config, {
        code: 200,
        status: 'success',
        uid: 'global-demo',
        data: state.settingsData,
      })
    }
    if (pathname === '/api/setting/update') {
      const group = body.group ?? body.section
      if (group && body.data) {
        state.settingsData = {
          ...state.settingsData,
          [group]: { ...(state.settingsData[group] ?? {}), ...body.data },
        }
      }
      return ok(config, { code: 200, status: 'success' })
    }
    if (pathname === '/api/setting/notify/channels') {
      return ok(config, {
        code: 200,
        status: 'success',
        channels: [
          {
            key: 'serverchan',
            nameKey: 'core.setting.notify.serverChanSection',
            descKey: 'core.setting.notify.serverChanTip',
            icon: 'send',
            group: 'builtin',
            order: 1,
            scopes: ['global', 'user'],
            kind: 'fields',
            enableField: ['Notify', 'IfServerChan'],
            summaryFields: ['ServerChanKey'],
            fields: {
              global: [
                {
                  group: 'Notify',
                  key: 'ServerChanKey',
                  labelKey: 'core.setting.notify.serverChanKey',
                  component: 'password',
                  required: true,
                },
              ],
            },
          },
          {
            key: 'mail',
            nameKey: 'core.setting.notify.mailSection',
            descKey: 'core.setting.notify.mailEnableTip',
            icon: 'mail',
            group: 'builtin',
            order: 2,
            scopes: ['global', 'user'],
            kind: 'fields',
            enableField: ['Notify', 'IfSMTP'],
            summaryFields: ['ToAddress'],
            fields: {
              global: [
                {
                  group: 'Notify',
                  key: 'ToAddress',
                  labelKey: 'core.setting.notify.from',
                  component: 'input',
                  required: true,
                },
              ],
            },
          },
          {
            key: 'webhook',
            nameKey: 'core.setting.notify.webhookName',
            descKey: 'core.setting.notify.webhookDesc',
            icon: 'api',
            group: 'custom',
            order: 3,
            scopes: ['global', 'user'],
            kind: 'custom',
            customBlock: 'webhook_list',
            fields: {},
          },
        ],
      })
    }
    if (pathname === '/api/setting/mirror-cdk') {
      return ok(config, { code: 200, status: 'success', data: { valid: false } })
    }

    // 12. 分享站 / 主题商店 / 更新检查
    if (pathname === '/api/share/auth/status') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: { authorized: false, username: '', displayName: '' },
      })
    }
    if (pathname === '/api/share/templates') {
      return ok(config, {
        code: 200,
        status: 'success',
        data: { items: [], page: 1, total: 0 },
      })
    }
    if (pathname === '/api/update/fluxdown/detect') {
      return ok(config, { code: 200, status: 'success', data: { installed: false } })
    }
    if (pathname === '/api/info/taskboard/state') {
      return ok(config, { code: 200, status: 'success', data: { games: [], weekly: [] } })
    }

    // 默认兜底返回 200，防止未列出的只读接口弹出报错提示
    return ok(config, { code: 200, status: 'success', data: {} })
  }

  axios.defaults.adapter = demoAdapter
}
