/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { M9AConfig_action } from './M9AConfig_action';
import type { M9AConfig_Device } from './M9AConfig_Device';
import type { M9AConfig_Embedded } from './M9AConfig_Embedded';
import type { M9AConfig_execution_session } from './M9AConfig_execution_session';
import type { M9AConfig_Game } from './M9AConfig_Game';
import type { M9AConfig_Info } from './M9AConfig_Info';
import type { M9AConfig_plugin_game } from './M9AConfig_plugin_game';
import type { M9AConfig_plugin_info } from './M9AConfig_plugin_info';
import type { M9AConfig_Run } from './M9AConfig_Run';
import type { M9AConfig_Selection } from './M9AConfig_Selection';
import type { M9AConfig_Task } from './M9AConfig_Task';
import type { M9AConfig_ui } from './M9AConfig_ui';
import type { M9AConfig_Update } from './M9AConfig_Update';
export type M9AConfig = {
    ui?: (M9AConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (M9AConfig_execution_session | null);
    /**
     * 游戏与设备
     */
    game?: (M9AConfig_plugin_game | null);
    /**
     * 原生配置操作
     */
    action?: (M9AConfig_action | null);
    info?: (M9AConfig_plugin_info | null);
    Device?: (M9AConfig_Device | null);
    Embedded?: (M9AConfig_Embedded | null);
    Game?: (M9AConfig_Game | null);
    Info?: (M9AConfig_Info | null);
    Run?: (M9AConfig_Run | null);
    Selection?: (M9AConfig_Selection | null);
    Task?: (M9AConfig_Task | null);
    Update?: (M9AConfig_Update | null);
};
