/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { BetterGIConfig_action } from './BetterGIConfig_action';
import type { BetterGIConfig_execution_session } from './BetterGIConfig_execution_session';
import type { BetterGIConfig_Game } from './BetterGIConfig_Game';
import type { BetterGIConfig_Info } from './BetterGIConfig_Info';
import type { BetterGIConfig_plugin_game } from './BetterGIConfig_plugin_game';
import type { BetterGIConfig_plugin_info } from './BetterGIConfig_plugin_info';
import type { BetterGIConfig_Run } from './BetterGIConfig_Run';
import type { BetterGIConfig_ui } from './BetterGIConfig_ui';
import type { BetterGIConfig_Update } from './BetterGIConfig_Update';
export type BetterGIConfig = {
    ui?: (BetterGIConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (BetterGIConfig_execution_session | null);
    /**
     * 游戏与设备
     */
    game?: (BetterGIConfig_plugin_game | null);
    /**
     * 原生配置操作
     */
    action?: (BetterGIConfig_action | null);
    info?: (BetterGIConfig_plugin_info | null);
    Update?: (BetterGIConfig_Update | null);
    Game?: (BetterGIConfig_Game | null);
    Info?: (BetterGIConfig_Info | null);
    Run?: (BetterGIConfig_Run | null);
};
