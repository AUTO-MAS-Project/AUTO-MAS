/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { HSRUserConfig_Control } from './HSRUserConfig_Control';
import type { HSRUserConfig_Data } from './HSRUserConfig_Data';
import type { HSRUserConfig_game } from './HSRUserConfig_game';
import type { HSRUserConfig_Info } from './HSRUserConfig_Info';
import type { HSRUserConfig_Managed } from './HSRUserConfig_Managed';
import type { HSRUserConfig_Notify } from './HSRUserConfig_Notify';
import type { HSRUserConfig_plugin_info } from './HSRUserConfig_plugin_info';
import type { HSRUserConfig_plugin_notify } from './HSRUserConfig_plugin_notify';
import type { HSRUserConfig_Stage } from './HSRUserConfig_Stage';
import type { HSRUserConfig_TaskOpt } from './HSRUserConfig_TaskOpt';
import type { HSRUserConfig_TaskSwitch } from './HSRUserConfig_TaskSwitch';
import type { HSRUserConfig_ui } from './HSRUserConfig_ui';
export type HSRUserConfig = {
    ui?: (HSRUserConfig_ui | null);
    /**
     * 游戏与设备
     */
    game?: (HSRUserConfig_game | null);
    info?: (HSRUserConfig_plugin_info | null);
    notify?: (HSRUserConfig_plugin_notify | null);
    Control?: (HSRUserConfig_Control | null);
    Data?: (HSRUserConfig_Data | null);
    Info?: (HSRUserConfig_Info | null);
    Managed?: (HSRUserConfig_Managed | null);
    Notify?: (HSRUserConfig_Notify | null);
    Stage?: (HSRUserConfig_Stage | null);
    TaskOpt?: (HSRUserConfig_TaskOpt | null);
    TaskSwitch?: (HSRUserConfig_TaskSwitch | null);
};

