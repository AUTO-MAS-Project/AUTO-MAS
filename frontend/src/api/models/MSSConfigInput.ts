/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MSSConfig_actionInput } from './MSSConfig_actionInput';
import type { MSSConfig_DeviceInput } from './MSSConfig_DeviceInput';
import type { MSSConfig_EmbeddedInput } from './MSSConfig_EmbeddedInput';
import type { MSSConfig_execution_sessionInput } from './MSSConfig_execution_sessionInput';
import type { MSSConfig_GameInput } from './MSSConfig_GameInput';
import type { MSSConfig_InfoInput } from './MSSConfig_InfoInput';
import type { MSSConfig_plugin_gameInput } from './MSSConfig_plugin_gameInput';
import type { MSSConfig_RunInput } from './MSSConfig_RunInput';
import type { MSSConfig_SelectionInput } from './MSSConfig_SelectionInput';
import type { MSSConfig_TaskInput } from './MSSConfig_TaskInput';
import type { MSSConfig_UpdateInput } from './MSSConfig_UpdateInput';
export type MSSConfigInput = {
    /**
     * 执行会话
     */
    execution_session?: (MSSConfig_execution_sessionInput | null);
    /**
     * 游戏与设备
     */
    game?: (MSSConfig_plugin_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (MSSConfig_actionInput | null);
    Device?: (MSSConfig_DeviceInput | null);
    Embedded?: (MSSConfig_EmbeddedInput | null);
    Game?: (MSSConfig_GameInput | null);
    Info?: (MSSConfig_InfoInput | null);
    Run?: (MSSConfig_RunInput | null);
    Selection?: (MSSConfig_SelectionInput | null);
    Task?: (MSSConfig_TaskInput | null);
    Update?: (MSSConfig_UpdateInput | null);
};
