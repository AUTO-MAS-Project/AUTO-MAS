/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { GeneralConfig_execution_sessionInput } from './GeneralConfig_execution_sessionInput';
import type { GeneralConfig_GameInput } from './GeneralConfig_GameInput';
import type { GeneralConfig_InfoInput } from './GeneralConfig_InfoInput';
import type { GeneralConfig_plugin_gameInput } from './GeneralConfig_plugin_gameInput';
import type { GeneralConfig_RunInput } from './GeneralConfig_RunInput';
import type { GeneralConfig_ScriptInput } from './GeneralConfig_ScriptInput';
export type GeneralConfigInput = {
    /**
     * 执行会话
     */
    execution_session?: (GeneralConfig_execution_sessionInput | null);
    /**
     * 游戏与设备
     */
    game?: (GeneralConfig_plugin_gameInput | null);
    Game?: (GeneralConfig_GameInput | null);
    Info?: (GeneralConfig_InfoInput | null);
    Run?: (GeneralConfig_RunInput | null);
    Script?: (GeneralConfig_ScriptInput | null);
};
