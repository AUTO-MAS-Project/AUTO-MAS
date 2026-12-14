/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MaaEndConfig_action } from './MaaEndConfig_action';
import type { MaaEndConfig_execution_session } from './MaaEndConfig_execution_session';
import type { MaaEndConfig_Game } from './MaaEndConfig_Game';
import type { MaaEndConfig_Info } from './MaaEndConfig_Info';
import type { MaaEndConfig_plugin_game } from './MaaEndConfig_plugin_game';
import type { MaaEndConfig_plugin_info } from './MaaEndConfig_plugin_info';
import type { MaaEndConfig_Run } from './MaaEndConfig_Run';
import type { MaaEndConfig_ui } from './MaaEndConfig_ui';
import type { MaaEndConfig_Update } from './MaaEndConfig_Update';
export type MaaEndConfig = {
    ui?: (MaaEndConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (MaaEndConfig_execution_session | null);
    game?: (MaaEndConfig_plugin_game | null);
    /**
     * 原生配置操作
     */
    action?: (MaaEndConfig_action | null);
    info?: (MaaEndConfig_plugin_info | null);
    Game?: (MaaEndConfig_Game | null);
    Info?: (MaaEndConfig_Info | null);
    Run?: (MaaEndConfig_Run | null);
    Update?: (MaaEndConfig_Update | null);
};
