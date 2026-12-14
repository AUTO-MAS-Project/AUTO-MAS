/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { HSRConfig_action } from './HSRConfig_action';
import type { HSRConfig_Cloud } from './HSRConfig_Cloud';
import type { HSRConfig_execution_session } from './HSRConfig_execution_session';
import type { HSRConfig_Game } from './HSRConfig_Game';
import type { HSRConfig_Info } from './HSRConfig_Info';
import type { HSRConfig_Managed } from './HSRConfig_Managed';
import type { HSRConfig_plugin_game } from './HSRConfig_plugin_game';
import type { HSRConfig_plugin_info } from './HSRConfig_plugin_info';
import type { HSRConfig_Run } from './HSRConfig_Run';
import type { HSRConfig_Stage } from './HSRConfig_Stage';
import type { HSRConfig_TaskMapping } from './HSRConfig_TaskMapping';
import type { HSRConfig_TaskOpt } from './HSRConfig_TaskOpt';
import type { HSRConfig_TaskSwitch } from './HSRConfig_TaskSwitch';
import type { HSRConfig_ui } from './HSRConfig_ui';
import type { HSRConfig_Update } from './HSRConfig_Update';
export type HSRConfig = {
    ui?: (HSRConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (HSRConfig_execution_session | null);
    game?: (HSRConfig_plugin_game | null);
    /**
     * 原生配置操作
     */
    action?: (HSRConfig_action | null);
    info?: (HSRConfig_plugin_info | null);
    Cloud?: (HSRConfig_Cloud | null);
    Game?: (HSRConfig_Game | null);
    Info?: (HSRConfig_Info | null);
    Managed?: (HSRConfig_Managed | null);
    Run?: (HSRConfig_Run | null);
    Stage?: (HSRConfig_Stage | null);
    TaskMapping?: (HSRConfig_TaskMapping | null);
    TaskOpt?: (HSRConfig_TaskOpt | null);
    TaskSwitch?: (HSRConfig_TaskSwitch | null);
    Update?: (HSRConfig_Update | null);
};
