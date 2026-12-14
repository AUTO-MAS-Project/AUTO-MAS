/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BetterGIConfig_actionInput } from './BetterGIConfig_actionInput';
import type { BetterGIConfig_execution_sessionInput } from './BetterGIConfig_execution_sessionInput';
import type { BetterGIConfig_GameInput } from './BetterGIConfig_GameInput';
import type { BetterGIConfig_InfoInput } from './BetterGIConfig_InfoInput';
import type { BetterGIConfig_plugin_gameInput } from './BetterGIConfig_plugin_gameInput';
import type { BetterGIConfig_RunInput } from './BetterGIConfig_RunInput';
import type { BetterGIConfig_UpdateInput } from './BetterGIConfig_UpdateInput';
export type BetterGIConfigInput = {
    /**
     * 执行会话
     */
    execution_session?: (BetterGIConfig_execution_sessionInput | null);
    /**
     * 游戏与设备
     */
    game?: (BetterGIConfig_plugin_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (BetterGIConfig_actionInput | null);
    Update?: (BetterGIConfig_UpdateInput | null);
    Game?: (BetterGIConfig_GameInput | null);
    Info?: (BetterGIConfig_InfoInput | null);
    Run?: (BetterGIConfig_RunInput | null);
};
