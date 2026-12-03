/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MaaEndUserConfig_DataInput } from './MaaEndUserConfig_DataInput';
import type { MaaEndUserConfig_gameInput } from './MaaEndUserConfig_gameInput';
import type { MaaEndUserConfig_InfoInput } from './MaaEndUserConfig_InfoInput';
import type { MaaEndUserConfig_NotifyInput } from './MaaEndUserConfig_NotifyInput';
import type { MaaEndUserConfig_plugin_infoInput } from './MaaEndUserConfig_plugin_infoInput';
import type { MaaEndUserConfig_plugin_notifyInput } from './MaaEndUserConfig_plugin_notifyInput';
import type { MaaEndUserConfig_TaskInput } from './MaaEndUserConfig_TaskInput';
export type MaaEndUserConfigInput = {
    /**
     * 游戏与设备
     */
    game?: (MaaEndUserConfig_gameInput | null);
    info?: (MaaEndUserConfig_plugin_infoInput | null);
    /**
     * 用户通知
     */
    notify?: (MaaEndUserConfig_plugin_notifyInput | null);
    Data?: (MaaEndUserConfig_DataInput | null);
    Info?: (MaaEndUserConfig_InfoInput | null);
    Notify?: (MaaEndUserConfig_NotifyInput | null);
    Task?: (MaaEndUserConfig_TaskInput | null);
};

