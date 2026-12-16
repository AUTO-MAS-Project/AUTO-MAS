/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ScriptEntry_execution_sessionInput } from './ScriptEntry_execution_sessionInput';
import type { ScriptEntry_gameInput } from './ScriptEntry_gameInput';
import type { ScriptEntry_infoInput } from './ScriptEntry_infoInput';
export type ScriptEntryInput = {
    /**
     * 执行会话
     */
    execution_session?: (ScriptEntry_execution_sessionInput | null);
    /**
     * 游戏与设备
     */
    game?: (ScriptEntry_gameInput | null);
    /**
     * 脚本信息
     */
    info?: (ScriptEntry_infoInput | null);
};
