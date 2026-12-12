/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ZzzOdUserConfig_action } from './ZzzOdUserConfig_action';
import type { ZzzOdUserConfig_Data } from './ZzzOdUserConfig_Data';
import type { ZzzOdUserConfig_Game } from './ZzzOdUserConfig_Game';
import type { ZzzOdUserConfig_Info } from './ZzzOdUserConfig_Info';
import type { ZzzOdUserConfig_Notify } from './ZzzOdUserConfig_Notify';
import type { ZzzOdUserConfig_OneDragon } from './ZzzOdUserConfig_OneDragon';
import type { ZzzOdUserConfig_plugin_game } from './ZzzOdUserConfig_plugin_game';
import type { ZzzOdUserConfig_plugin_info } from './ZzzOdUserConfig_plugin_info';
import type { ZzzOdUserConfig_plugin_notify } from './ZzzOdUserConfig_plugin_notify';
import type { ZzzOdUserConfig_ui } from './ZzzOdUserConfig_ui';
export type ZzzOdUserConfig = {
    ui?: (ZzzOdUserConfig_ui | null);
    game?: (ZzzOdUserConfig_plugin_game | null);
    /**
     * 原生配置操作
     */
    action?: (ZzzOdUserConfig_action | null);
    info?: (ZzzOdUserConfig_plugin_info | null);
    /**
     * 用户通知
     */
    notify?: (ZzzOdUserConfig_plugin_notify | null);
    Data?: (ZzzOdUserConfig_Data | null);
    Game?: (ZzzOdUserConfig_Game | null);
    Info?: (ZzzOdUserConfig_Info | null);
    Notify?: (ZzzOdUserConfig_Notify | null);
    OneDragon?: (ZzzOdUserConfig_OneDragon | null);
};
