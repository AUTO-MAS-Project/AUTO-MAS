/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OkwwUserConfig_actionInput } from './OkwwUserConfig_actionInput';
import type { OkwwUserConfig_DataInput } from './OkwwUserConfig_DataInput';
import type { OkwwUserConfig_gameInput } from './OkwwUserConfig_gameInput';
import type { OkwwUserConfig_InfoInput } from './OkwwUserConfig_InfoInput';
import type { OkwwUserConfig_NotifyInput } from './OkwwUserConfig_NotifyInput';
import type { OkwwUserConfig_plugin_infoInput } from './OkwwUserConfig_plugin_infoInput';
import type { OkwwUserConfig_plugin_notifyInput } from './OkwwUserConfig_plugin_notifyInput';
import type { OkwwUserConfig_TaskInput } from './OkwwUserConfig_TaskInput';
export type OkwwUserConfigInput = {
    game?: (OkwwUserConfig_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (OkwwUserConfig_actionInput | null);
    info?: (OkwwUserConfig_plugin_infoInput | null);
    /**
     * 用户通知
     */
    notify?: (OkwwUserConfig_plugin_notifyInput | null);
    Data?: (OkwwUserConfig_DataInput | null);
    Info?: (OkwwUserConfig_InfoInput | null);
    Notify?: (OkwwUserConfig_NotifyInput | null);
    Task?: (OkwwUserConfig_TaskInput | null);
};
