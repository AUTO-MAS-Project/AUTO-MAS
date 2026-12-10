/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OkNteUserConfig_action } from './OkNteUserConfig_action';
import type { OkNteUserConfig_Data } from './OkNteUserConfig_Data';
import type { OkNteUserConfig_game } from './OkNteUserConfig_game';
import type { OkNteUserConfig_Info } from './OkNteUserConfig_Info';
import type { OkNteUserConfig_Notify } from './OkNteUserConfig_Notify';
import type { OkNteUserConfig_plugin_info } from './OkNteUserConfig_plugin_info';
import type { OkNteUserConfig_plugin_notify } from './OkNteUserConfig_plugin_notify';
import type { OkNteUserConfig_Task } from './OkNteUserConfig_Task';
import type { OkNteUserConfig_ui } from './OkNteUserConfig_ui';
export type OkNteUserConfig = {
    ui?: (OkNteUserConfig_ui | null);
    game?: (OkNteUserConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (OkNteUserConfig_action | null);
    info?: (OkNteUserConfig_plugin_info | null);
    /**
     * 用户通知
     */
    notify?: (OkNteUserConfig_plugin_notify | null);
    Data?: (OkNteUserConfig_Data | null);
    Info?: (OkNteUserConfig_Info | null);
    Notify?: (OkNteUserConfig_Notify | null);
    Task?: (OkNteUserConfig_Task | null);
};
