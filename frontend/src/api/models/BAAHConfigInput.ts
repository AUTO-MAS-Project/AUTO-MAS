/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHConfig_actionInput } from './BAAHConfig_actionInput';
import type { BAAHConfig_execution_sessionInput } from './BAAHConfig_execution_sessionInput';
import type { BAAHConfig_gameInput } from './BAAHConfig_gameInput';
import type { BAAHConfig_InfoInput } from './BAAHConfig_InfoInput';
import type { BAAHConfig_RunInput } from './BAAHConfig_RunInput';
import type { BAAHConfig_ScriptInput } from './BAAHConfig_ScriptInput';
import type { BAAHConfig_UpdateInput } from './BAAHConfig_UpdateInput';
export type BAAHConfigInput = {
    /**
     * 执行会话
     */
    execution_session?: (BAAHConfig_execution_sessionInput | null);
    /**
     * 游戏与设备
     */
    game?: (BAAHConfig_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (BAAHConfig_actionInput | null);
    Update?: (BAAHConfig_UpdateInput | null);
    Info?: (BAAHConfig_InfoInput | null);
    Run?: (BAAHConfig_RunInput | null);
    Script?: (BAAHConfig_ScriptInput | null);
};
