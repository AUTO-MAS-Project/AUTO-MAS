/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MaaEndConfig_actionInput } from './MaaEndConfig_actionInput';
import type { MaaEndConfig_execution_sessionInput } from './MaaEndConfig_execution_sessionInput';
import type { MaaEndConfig_GameInput } from './MaaEndConfig_GameInput';
import type { MaaEndConfig_InfoInput } from './MaaEndConfig_InfoInput';
import type { MaaEndConfig_plugin_gameInput } from './MaaEndConfig_plugin_gameInput';
import type { MaaEndConfig_RunInput } from './MaaEndConfig_RunInput';
import type { MaaEndConfig_UpdateInput } from './MaaEndConfig_UpdateInput';
export type MaaEndConfigInput = {
    /**
     * 执行会话
     */
    execution_session?: (MaaEndConfig_execution_sessionInput | null);
    game?: (MaaEndConfig_plugin_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (MaaEndConfig_actionInput | null);
    Game?: (MaaEndConfig_GameInput | null);
    Info?: (MaaEndConfig_InfoInput | null);
    Run?: (MaaEndConfig_RunInput | null);
    Update?: (MaaEndConfig_UpdateInput | null);
};
