/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ScriptIndexItem = {
    /**
     * 唯一标识符
     */
    uid: string;
    /**
     * 插件注册的配置类型
     */
    type: string;
    /**
     * 对应的游戏活动标识，无游戏归属时为空
     */
    activityGame?: (string | null);
    /**
     * 所属插件当前是否可用；插件托管的插件不在已启用状态时为 false
     */
    pluginAvailable?: boolean;
    desktopSessionReason?: ('unsupported_config' | 'plugin_unsupported' | 'plugin_unavailable' | 'invalid_device' | null);
    /**
     * 查询单个托管时返回当前配置是否支持桌面分身
     */
    desktopSessionSupported?: (boolean | null);
};
