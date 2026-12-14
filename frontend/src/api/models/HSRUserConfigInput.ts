/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { HSRUserConfig_actionInput } from './HSRUserConfig_actionInput';
import type { HSRUserConfig_ControlInput } from './HSRUserConfig_ControlInput';
import type { HSRUserConfig_DataInput } from './HSRUserConfig_DataInput';
import type { HSRUserConfig_gameInput } from './HSRUserConfig_gameInput';
import type { HSRUserConfig_InfoInput } from './HSRUserConfig_InfoInput';
import type { HSRUserConfig_ManagedInput } from './HSRUserConfig_ManagedInput';
import type { HSRUserConfig_NotifyInput } from './HSRUserConfig_NotifyInput';
import type { HSRUserConfig_plugin_infoInput } from './HSRUserConfig_plugin_infoInput';
import type { HSRUserConfig_plugin_notifyInput } from './HSRUserConfig_plugin_notifyInput';
import type { HSRUserConfig_StageInput } from './HSRUserConfig_StageInput';
import type { HSRUserConfig_TaskOptInput } from './HSRUserConfig_TaskOptInput';
import type { HSRUserConfig_TaskSwitchInput } from './HSRUserConfig_TaskSwitchInput';
export type HSRUserConfigInput = {
    game?: (HSRUserConfig_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (HSRUserConfig_actionInput | null);
    info?: (HSRUserConfig_plugin_infoInput | null);
    notify?: (HSRUserConfig_plugin_notifyInput | null);
    Control?: (HSRUserConfig_ControlInput | null);
    Data?: (HSRUserConfig_DataInput | null);
    Info?: (HSRUserConfig_InfoInput | null);
    Managed?: (HSRUserConfig_ManagedInput | null);
    Notify?: (HSRUserConfig_NotifyInput | null);
    Stage?: (HSRUserConfig_StageInput | null);
    TaskOpt?: (HSRUserConfig_TaskOptInput | null);
    TaskSwitch?: (HSRUserConfig_TaskSwitchInput | null);
};
