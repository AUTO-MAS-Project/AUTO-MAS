/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BAAHConfig_action } from './BAAHConfig_action';
import type { BAAHConfig_execution_session } from './BAAHConfig_execution_session';
import type { BAAHConfig_game } from './BAAHConfig_game';
import type { BAAHConfig_Info } from './BAAHConfig_Info';
import type { BAAHConfig_plugin_info } from './BAAHConfig_plugin_info';
import type { BAAHConfig_Run } from './BAAHConfig_Run';
import type { BAAHConfig_Script } from './BAAHConfig_Script';
import type { BAAHConfig_ui } from './BAAHConfig_ui';
import type { BAAHConfig_Update } from './BAAHConfig_Update';
export type BAAHConfig = {
    ui?: (BAAHConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (BAAHConfig_execution_session | null);
    /**
     * 游戏与设备
     */
    game?: (BAAHConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (BAAHConfig_action | null);
    info?: (BAAHConfig_plugin_info | null);
    Update?: (BAAHConfig_Update | null);
    Info?: (BAAHConfig_Info | null);
    Run?: (BAAHConfig_Run | null);
    Script?: (BAAHConfig_Script | null);
};
