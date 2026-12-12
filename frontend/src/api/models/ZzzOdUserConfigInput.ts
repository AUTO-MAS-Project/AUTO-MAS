/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ZzzOdUserConfig_actionInput } from './ZzzOdUserConfig_actionInput';
import type { ZzzOdUserConfig_DataInput } from './ZzzOdUserConfig_DataInput';
import type { ZzzOdUserConfig_GameInput } from './ZzzOdUserConfig_GameInput';
import type { ZzzOdUserConfig_InfoInput } from './ZzzOdUserConfig_InfoInput';
import type { ZzzOdUserConfig_NotifyInput } from './ZzzOdUserConfig_NotifyInput';
import type { ZzzOdUserConfig_OneDragonInput } from './ZzzOdUserConfig_OneDragonInput';
import type { ZzzOdUserConfig_plugin_gameInput } from './ZzzOdUserConfig_plugin_gameInput';
import type { ZzzOdUserConfig_plugin_infoInput } from './ZzzOdUserConfig_plugin_infoInput';
import type { ZzzOdUserConfig_plugin_notifyInput } from './ZzzOdUserConfig_plugin_notifyInput';
export type ZzzOdUserConfigInput = {
    game?: (ZzzOdUserConfig_plugin_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (ZzzOdUserConfig_actionInput | null);
    info?: (ZzzOdUserConfig_plugin_infoInput | null);
    /**
     * 用户通知
     */
    notify?: (ZzzOdUserConfig_plugin_notifyInput | null);
    Data?: (ZzzOdUserConfig_DataInput | null);
    Game?: (ZzzOdUserConfig_GameInput | null);
    Info?: (ZzzOdUserConfig_InfoInput | null);
    Notify?: (ZzzOdUserConfig_NotifyInput | null);
    OneDragon?: (ZzzOdUserConfig_OneDragonInput | null);
};
