/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OkwwUserConfig_action } from './OkwwUserConfig_action';
import type { OkwwUserConfig_Data } from './OkwwUserConfig_Data';
import type { OkwwUserConfig_game } from './OkwwUserConfig_game';
import type { OkwwUserConfig_Info } from './OkwwUserConfig_Info';
import type { OkwwUserConfig_Notify } from './OkwwUserConfig_Notify';
import type { OkwwUserConfig_plugin_info } from './OkwwUserConfig_plugin_info';
import type { OkwwUserConfig_plugin_notify } from './OkwwUserConfig_plugin_notify';
import type { OkwwUserConfig_Task } from './OkwwUserConfig_Task';
import type { OkwwUserConfig_ui } from './OkwwUserConfig_ui';
export type OkwwUserConfig = {
    ui?: (OkwwUserConfig_ui | null);
    game?: (OkwwUserConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (OkwwUserConfig_action | null);
    info?: (OkwwUserConfig_plugin_info | null);
    /**
     * 用户通知
     */
    notify?: (OkwwUserConfig_plugin_notify | null);
    Data?: (OkwwUserConfig_Data | null);
    Info?: (OkwwUserConfig_Info | null);
    Notify?: (OkwwUserConfig_Notify | null);
    Task?: (OkwwUserConfig_Task | null);
};
