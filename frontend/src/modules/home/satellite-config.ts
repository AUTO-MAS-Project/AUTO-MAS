import centerIcon from '@/shared/assets/AUTO-MAS.ico'
import arknightsIcon from '@/shared/assets/MAA.png'
import starrailIcon from '@/shared/assets/SRC.png'
import reverse1999Icon from '@/shared/assets/M9A.ico'
import endfieldIcon from '@/shared/assets/MaaEnd.png'
import wutheringwavesIcon from '@/shared/assets/ok-ww.ico'
import nteIcon from '@/shared/assets/ok-nte.ico'
import genshinIcon from '@/shared/assets/bettergi.ico'
import zenlessIcon from '@/shared/assets/zzz-od.ico'
import bluearchiveIcon from '@/shared/assets/baah.png'
import infinitynikkiIcon from '@/shared/assets/whimbox.png'
import stellasoraIcon from '@/shared/assets/mss.png'
import type { PluginProvidedScriptType } from '@/api'

/** 主页内置的游戏卫星资源，与专项插件的名称、图标和包身份无关。 */
const GAME_SATELLITES = [
  { game: 'arknights', iconUrl: arknightsIcon },
  { game: 'starrail', iconUrl: starrailIcon },
  { game: 'reverse1999', iconUrl: reverse1999Icon },
  { game: 'endfield', iconUrl: endfieldIcon },
  { game: 'wutheringwaves', iconUrl: wutheringwavesIcon },
  { game: 'nte', iconUrl: nteIcon },
  { game: 'genshin', iconUrl: genshinIcon },
  { game: 'zenless', iconUrl: zenlessIcon },
  { game: 'stellasora', iconUrl: stellasoraIcon },
  { game: 'bluearchive', iconUrl: bluearchiveIcon },
  { game: 'infinitynikki', iconUrl: infinitynikkiIcon },
] as const

export interface OrbitModule {
  /** 同一游戏的所有专项共用一颗卫星。 */
  key: string
  game: string
  label: string
  iconUrl: string
  scriptIds: string[]
}

export interface OrbitScript {
  uid: string
  type: string
  activityGame?: string | null
}

type GameDeclaration = Pick<PluginProvidedScriptType, 'scriptKey' | 'activityGame'>

export const centerIconUrl = centerIcon

/** 已启用专项声明决定游戏卫星是否展示；没有托管实例时仍可展示。 */
export function buildOrbitModules(
  scripts: readonly OrbitScript[],
  declarations: Iterable<GameDeclaration>,
  t: (key: string) => string
): OrbitModule[] {
  const gameByType = new Map(
    [...declarations].flatMap(item =>
      item.activityGame ? [[item.scriptKey, item.activityGame] as const] : []
    )
  )
  const installedGames = new Set(gameByType.values())
  return GAME_SATELLITES.flatMap(({ game, iconUrl }) =>
    installedGames.has(game)
      ? [
          {
            key: game,
            game,
            label: t(`core.home.game.${game}`),
            iconUrl,
            scriptIds: scripts
              .filter(script => (script.activityGame ?? gameByType.get(script.type)) === game)
              .map(script => script.uid),
          },
        ]
      : []
  )
}

/** 脚本 ID → 游戏卫星键，排期和历史失败状态按游戏汇总。 */
export function orbitKeysByScriptId(modules: readonly OrbitModule[]): Map<string, string> {
  const keys = new Map<string, string>()
  for (const module of modules) {
    for (const scriptId of module.scriptIds) keys.set(scriptId, module.key)
  }
  return keys
}
