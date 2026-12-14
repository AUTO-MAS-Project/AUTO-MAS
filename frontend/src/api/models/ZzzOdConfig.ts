/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ZzzOdConfig_action } from './ZzzOdConfig_action';
import type { ZzzOdConfig_execution_session } from './ZzzOdConfig_execution_session';
import type { ZzzOdConfig_Game } from './ZzzOdConfig_Game';
import type { ZzzOdConfig_Info } from './ZzzOdConfig_Info';
import type { ZzzOdConfig_plugin_game } from './ZzzOdConfig_plugin_game';
import type { ZzzOdConfig_plugin_info } from './ZzzOdConfig_plugin_info';
import type { ZzzOdConfig_Run } from './ZzzOdConfig_Run';
import type { ZzzOdConfig_ui } from './ZzzOdConfig_ui';
export type ZzzOdConfig = {
    ui?: (ZzzOdConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (ZzzOdConfig_execution_session | null);
    game?: (ZzzOdConfig_plugin_game | null);
    /**
     * 原生配置操作
     */
    action?: (ZzzOdConfig_action | null);
    info?: (ZzzOdConfig_plugin_info | null);
    Game?: (ZzzOdConfig_Game | null);
    Info?: (ZzzOdConfig_Info | null);
    Run?: (ZzzOdConfig_Run | null);
};
