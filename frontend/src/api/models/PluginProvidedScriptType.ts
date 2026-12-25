/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { UiHintsMap } from './UiHintsMap';
/**
 * 已启用专项在宿主登记的配置类型及能力。
 */
export type PluginProvidedScriptType = {
    /**
     * 创建托管时使用的脚本类型标识
     */
    scriptKey: string;
    scriptConfigType: string;
    userConfigType: string;
    planConfigType?: (string | null);
    /**
     * 新建托管时的展示分组
     */
    creationGroup?: ('general' | 'specialized' | null);
    /**
     * 创建计划时必须选择所属托管
     */
    planRequiresScript?: boolean;
    /**
     * 专项声明的游戏标识，供首页活动与卫星展示使用
     */
    activityGame?: (string | null);
    /**
     * 是否支持自动代理桌面分身，单个托管的可用性由运行时检查决定
     */
    supportsDesktopSession: boolean;
    /**
     * 用户配置是否声明 info.id
     */
    hasAccountField: boolean;
    /**
     * 用户配置是否声明 info.password
     */
    hasPasswordField: boolean;
    /**
     * 账号配置的字段定义底板；空账号列表也可查询可选来源
     */
    userConfigHints?: UiHintsMap;
    firstAccountMode?: PluginProvidedScriptType.firstAccountMode;
    blockSurfaces?: Array<'script' | 'setup' | 'user' | 'plan'>;
};
export namespace PluginProvidedScriptType {
    export enum firstAccountMode {
        DIRECT = 'direct',
        WIZARD = 'wizard',
    }
}
