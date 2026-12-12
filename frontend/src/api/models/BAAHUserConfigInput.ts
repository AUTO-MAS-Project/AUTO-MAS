/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHUserConfig_actionInput } from './BAAHUserConfig_actionInput';
import type { BAAHUserConfig_DataInput } from './BAAHUserConfig_DataInput';
import type { BAAHUserConfig_gameInput } from './BAAHUserConfig_gameInput';
import type { BAAHUserConfig_InfoInput } from './BAAHUserConfig_InfoInput';
import type { BAAHUserConfig_NotifyInput } from './BAAHUserConfig_NotifyInput';
import type { BAAHUserConfig_plugin_infoInput } from './BAAHUserConfig_plugin_infoInput';
import type { BAAHUserConfig_plugin_notifyInput } from './BAAHUserConfig_plugin_notifyInput';
export type BAAHUserConfigInput = {
    /**
     * 游戏与设备
     */
    game?: (BAAHUserConfig_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (BAAHUserConfig_actionInput | null);
    info?: (BAAHUserConfig_plugin_infoInput | null);
    /**
     * 用户通知
     */
    notify?: (BAAHUserConfig_plugin_notifyInput | null);
    Data?: (BAAHUserConfig_DataInput | null);
    Info?: (BAAHUserConfig_InfoInput | null);
    Notify?: (BAAHUserConfig_NotifyInput | null);
};
