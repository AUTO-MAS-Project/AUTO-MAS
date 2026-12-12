/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MSSUserConfig_action } from './MSSUserConfig_action';
import type { MSSUserConfig_Data } from './MSSUserConfig_Data';
import type { MSSUserConfig_Device } from './MSSUserConfig_Device';
import type { MSSUserConfig_game } from './MSSUserConfig_game';
import type { MSSUserConfig_Info } from './MSSUserConfig_Info';
import type { MSSUserConfig_Notify } from './MSSUserConfig_Notify';
import type { MSSUserConfig_plugin_info } from './MSSUserConfig_plugin_info';
import type { MSSUserConfig_plugin_notify } from './MSSUserConfig_plugin_notify';
import type { MSSUserConfig_Task } from './MSSUserConfig_Task';
import type { MSSUserConfig_ui } from './MSSUserConfig_ui';
export type MSSUserConfig = {
    ui?: (MSSUserConfig_ui | null);
    /**
     * 游戏与设备
     */
    game?: (MSSUserConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (MSSUserConfig_action | null);
    info?: (MSSUserConfig_plugin_info | null);
    /**
     * 用户通知
     */
    notify?: (MSSUserConfig_plugin_notify | null);
    Data?: (MSSUserConfig_Data | null);
    Device?: (MSSUserConfig_Device | null);
    Info?: (MSSUserConfig_Info | null);
    Notify?: (MSSUserConfig_Notify | null);
    Task?: (MSSUserConfig_Task | null);
};
