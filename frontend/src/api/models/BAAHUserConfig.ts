/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHUserConfig_action } from './BAAHUserConfig_action';
import type { BAAHUserConfig_Data } from './BAAHUserConfig_Data';
import type { BAAHUserConfig_game } from './BAAHUserConfig_game';
import type { BAAHUserConfig_Info } from './BAAHUserConfig_Info';
import type { BAAHUserConfig_Notify } from './BAAHUserConfig_Notify';
import type { BAAHUserConfig_plugin_info } from './BAAHUserConfig_plugin_info';
import type { BAAHUserConfig_plugin_notify } from './BAAHUserConfig_plugin_notify';
import type { BAAHUserConfig_ui } from './BAAHUserConfig_ui';
export type BAAHUserConfig = {
    ui?: (BAAHUserConfig_ui | null);
    /**
     * 游戏与设备
     */
    game?: (BAAHUserConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (BAAHUserConfig_action | null);
    info?: (BAAHUserConfig_plugin_info | null);
    /**
     * 用户通知
     */
    notify?: (BAAHUserConfig_plugin_notify | null);
    Data?: (BAAHUserConfig_Data | null);
    Info?: (BAAHUserConfig_Info | null);
    Notify?: (BAAHUserConfig_Notify | null);
};
