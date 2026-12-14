/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { HSRConfig_actionInput } from './HSRConfig_actionInput';
import type { HSRConfig_CloudInput } from './HSRConfig_CloudInput';
import type { HSRConfig_execution_sessionInput } from './HSRConfig_execution_sessionInput';
import type { HSRConfig_GameInput } from './HSRConfig_GameInput';
import type { HSRConfig_InfoInput } from './HSRConfig_InfoInput';
import type { HSRConfig_ManagedInput } from './HSRConfig_ManagedInput';
import type { HSRConfig_plugin_gameInput } from './HSRConfig_plugin_gameInput';
import type { HSRConfig_RunInput } from './HSRConfig_RunInput';
import type { HSRConfig_StageInput } from './HSRConfig_StageInput';
import type { HSRConfig_TaskMappingInput } from './HSRConfig_TaskMappingInput';
import type { HSRConfig_TaskOptInput } from './HSRConfig_TaskOptInput';
import type { HSRConfig_TaskSwitchInput } from './HSRConfig_TaskSwitchInput';
import type { HSRConfig_UpdateInput } from './HSRConfig_UpdateInput';
export type HSRConfigInput = {
    /**
     * 执行会话
     */
    execution_session?: (HSRConfig_execution_sessionInput | null);
    game?: (HSRConfig_plugin_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (HSRConfig_actionInput | null);
    Cloud?: (HSRConfig_CloudInput | null);
    Game?: (HSRConfig_GameInput | null);
    Info?: (HSRConfig_InfoInput | null);
    Managed?: (HSRConfig_ManagedInput | null);
    Run?: (HSRConfig_RunInput | null);
    Stage?: (HSRConfig_StageInput | null);
    TaskMapping?: (HSRConfig_TaskMappingInput | null);
    TaskOpt?: (HSRConfig_TaskOptInput | null);
    TaskSwitch?: (HSRConfig_TaskSwitchInput | null);
    Update?: (HSRConfig_UpdateInput | null);
};
