/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OkNteUserConfig_actionInput } from './OkNteUserConfig_actionInput';
import type { OkNteUserConfig_DataInput } from './OkNteUserConfig_DataInput';
import type { OkNteUserConfig_gameInput } from './OkNteUserConfig_gameInput';
import type { OkNteUserConfig_InfoInput } from './OkNteUserConfig_InfoInput';
import type { OkNteUserConfig_NotifyInput } from './OkNteUserConfig_NotifyInput';
import type { OkNteUserConfig_plugin_infoInput } from './OkNteUserConfig_plugin_infoInput';
import type { OkNteUserConfig_plugin_notifyInput } from './OkNteUserConfig_plugin_notifyInput';
import type { OkNteUserConfig_TaskInput } from './OkNteUserConfig_TaskInput';
export type OkNteUserConfigInput = {
    game?: (OkNteUserConfig_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (OkNteUserConfig_actionInput | null);
    info?: (OkNteUserConfig_plugin_infoInput | null);
    /**
     * 用户通知
     */
    notify?: (OkNteUserConfig_plugin_notifyInput | null);
    Data?: (OkNteUserConfig_DataInput | null);
    Info?: (OkNteUserConfig_InfoInput | null);
    Notify?: (OkNteUserConfig_NotifyInput | null);
    Task?: (OkNteUserConfig_TaskInput | null);
};
