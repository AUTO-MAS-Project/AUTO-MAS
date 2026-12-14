/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { SrcConfig_actionInput } from './SrcConfig_actionInput';
import type { SrcConfig_execution_sessionInput } from './SrcConfig_execution_sessionInput';
import type { SrcConfig_gameInput } from './SrcConfig_gameInput';
import type { SrcConfig_InfoInput } from './SrcConfig_InfoInput';
import type { SrcConfig_RunInput } from './SrcConfig_RunInput';
import type { SrcConfig_UpdateInput } from './SrcConfig_UpdateInput';
export type SrcConfigInput = {
    /**
     * 执行会话
     */
    execution_session?: (SrcConfig_execution_sessionInput | null);
    /**
     * 游戏与设备
     */
    game?: (SrcConfig_gameInput | null);
    /**
     * 原生配置操作
     */
    action?: (SrcConfig_actionInput | null);
    Update?: (SrcConfig_UpdateInput | null);
    Info?: (SrcConfig_InfoInput | null);
    Run?: (SrcConfig_RunInput | null);
};
