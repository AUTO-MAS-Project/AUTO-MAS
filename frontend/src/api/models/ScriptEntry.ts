/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ScriptEntry_execution_session } from './ScriptEntry_execution_session';
import type { ScriptEntry_game } from './ScriptEntry_game';
import type { ScriptEntry_info } from './ScriptEntry_info';
import type { ScriptEntry_ui } from './ScriptEntry_ui';
export type ScriptEntry = {
    ui?: (ScriptEntry_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (ScriptEntry_execution_session | null);
    /**
     * 游戏与设备
     */
    game?: (ScriptEntry_game | null);
    /**
     * 脚本信息
     */
    info?: (ScriptEntry_info | null);
};
