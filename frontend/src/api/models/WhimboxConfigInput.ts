/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { WhimboxConfig_actionInput } from './WhimboxConfig_actionInput';
import type { WhimboxConfig_execution_sessionInput } from './WhimboxConfig_execution_sessionInput';
import type { WhimboxConfig_gameInput } from './WhimboxConfig_gameInput';
import type { WhimboxConfig_InfoInput } from './WhimboxConfig_InfoInput';
import type { WhimboxConfig_RunInput } from './WhimboxConfig_RunInput';
import type { WhimboxConfig_UpdateInput } from './WhimboxConfig_UpdateInput';
export type WhimboxConfigInput = {
    /**
     * 执行会话
     */
    execution_session?: (WhimboxConfig_execution_sessionInput | null);
    /**
     * 游戏与设备
     */
    game?: (WhimboxConfig_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (WhimboxConfig_actionInput | null);
    Info?: (WhimboxConfig_InfoInput | null);
    Run?: (WhimboxConfig_RunInput | null);
    Update?: (WhimboxConfig_UpdateInput | null);
};
