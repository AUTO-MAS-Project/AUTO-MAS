/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MaaEndUserConfig_action } from './MaaEndUserConfig_action';
import type { MaaEndUserConfig_Data } from './MaaEndUserConfig_Data';
import type { MaaEndUserConfig_game } from './MaaEndUserConfig_game';
import type { MaaEndUserConfig_Info } from './MaaEndUserConfig_Info';
import type { MaaEndUserConfig_Notify } from './MaaEndUserConfig_Notify';
import type { MaaEndUserConfig_plugin_info } from './MaaEndUserConfig_plugin_info';
import type { MaaEndUserConfig_plugin_notify } from './MaaEndUserConfig_plugin_notify';
import type { MaaEndUserConfig_Task } from './MaaEndUserConfig_Task';
import type { MaaEndUserConfig_ui } from './MaaEndUserConfig_ui';
export type MaaEndUserConfig = {
    ui?: (MaaEndUserConfig_ui | null);
    game?: (MaaEndUserConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (MaaEndUserConfig_action | null);
    info?: (MaaEndUserConfig_plugin_info | null);
    /**
     * 用户通知
     */
    notify?: (MaaEndUserConfig_plugin_notify | null);
    Data?: (MaaEndUserConfig_Data | null);
    Info?: (MaaEndUserConfig_Info | null);
    Notify?: (MaaEndUserConfig_Notify | null);
    Task?: (MaaEndUserConfig_Task | null);
};
