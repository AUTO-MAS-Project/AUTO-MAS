/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MaaConfig_action } from './MaaConfig_action';
import type { MaaConfig_execution_session } from './MaaConfig_execution_session';
import type { MaaConfig_game } from './MaaConfig_game';
import type { MaaConfig_Info } from './MaaConfig_Info';
import type { MaaConfig_plugin_info } from './MaaConfig_plugin_info';
import type { MaaConfig_Run } from './MaaConfig_Run';
import type { MaaConfig_ui } from './MaaConfig_ui';
import type { MaaConfig_Update } from './MaaConfig_Update';
export type MaaConfig = {
    ui?: (MaaConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (MaaConfig_execution_session | null);
    /**
     * 游戏与设备
     */
    game?: (MaaConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (MaaConfig_action | null);
    info?: (MaaConfig_plugin_info | null);
    Info?: (MaaConfig_Info | null);
    Run?: (MaaConfig_Run | null);
    Update?: (MaaConfig_Update | null);
};
