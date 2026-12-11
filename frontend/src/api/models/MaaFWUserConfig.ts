/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MaaFWUserConfig_action } from './MaaFWUserConfig_action';
import type { MaaFWUserConfig_Data } from './MaaFWUserConfig_Data';
import type { MaaFWUserConfig_Device } from './MaaFWUserConfig_Device';
import type { MaaFWUserConfig_game } from './MaaFWUserConfig_game';
import type { MaaFWUserConfig_Info } from './MaaFWUserConfig_Info';
import type { MaaFWUserConfig_Notify } from './MaaFWUserConfig_Notify';
import type { MaaFWUserConfig_plugin_info } from './MaaFWUserConfig_plugin_info';
import type { MaaFWUserConfig_plugin_notify } from './MaaFWUserConfig_plugin_notify';
import type { MaaFWUserConfig_Task } from './MaaFWUserConfig_Task';
import type { MaaFWUserConfig_ui } from './MaaFWUserConfig_ui';
export type MaaFWUserConfig = {
    ui?: (MaaFWUserConfig_ui | null);
    /**
     * 游戏与设备
     */
    game?: (MaaFWUserConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (MaaFWUserConfig_action | null);
    info?: (MaaFWUserConfig_plugin_info | null);
    /**
     * 用户通知
     */
    notify?: (MaaFWUserConfig_plugin_notify | null);
    Data?: (MaaFWUserConfig_Data | null);
    Device?: (MaaFWUserConfig_Device | null);
    Info?: (MaaFWUserConfig_Info | null);
    Notify?: (MaaFWUserConfig_Notify | null);
    Task?: (MaaFWUserConfig_Task | null);
};
