/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { M9AUserConfig_action } from './M9AUserConfig_action';
import type { M9AUserConfig_Data } from './M9AUserConfig_Data';
import type { M9AUserConfig_Device } from './M9AUserConfig_Device';
import type { M9AUserConfig_game } from './M9AUserConfig_game';
import type { M9AUserConfig_Info } from './M9AUserConfig_Info';
import type { M9AUserConfig_Notify } from './M9AUserConfig_Notify';
import type { M9AUserConfig_plugin_info } from './M9AUserConfig_plugin_info';
import type { M9AUserConfig_plugin_notify } from './M9AUserConfig_plugin_notify';
import type { M9AUserConfig_Task } from './M9AUserConfig_Task';
import type { M9AUserConfig_ui } from './M9AUserConfig_ui';
export type M9AUserConfig = {
    ui?: (M9AUserConfig_ui | null);
    /**
     * 游戏与设备
     */
    game?: (M9AUserConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (M9AUserConfig_action | null);
    info?: (M9AUserConfig_plugin_info | null);
    /**
     * 用户通知
     */
    notify?: (M9AUserConfig_plugin_notify | null);
    Data?: (M9AUserConfig_Data | null);
    Device?: (M9AUserConfig_Device | null);
    Info?: (M9AUserConfig_Info | null);
    Notify?: (M9AUserConfig_Notify | null);
    Task?: (M9AUserConfig_Task | null);
};
