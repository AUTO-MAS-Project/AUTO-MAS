/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OkNteConfig_action } from './OkNteConfig_action';
import type { OkNteConfig_execution_session } from './OkNteConfig_execution_session';
import type { OkNteConfig_Game } from './OkNteConfig_Game';
import type { OkNteConfig_Info } from './OkNteConfig_Info';
import type { OkNteConfig_plugin_game } from './OkNteConfig_plugin_game';
import type { OkNteConfig_plugin_info } from './OkNteConfig_plugin_info';
import type { OkNteConfig_Run } from './OkNteConfig_Run';
import type { OkNteConfig_Script } from './OkNteConfig_Script';
import type { OkNteConfig_ui } from './OkNteConfig_ui';
export type OkNteConfig = {
    ui?: (OkNteConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (OkNteConfig_execution_session | null);
    game?: (OkNteConfig_plugin_game | null);
    /**
     * 原生配置操作
     */
    action?: (OkNteConfig_action | null);
    info?: (OkNteConfig_plugin_info | null);
    Game?: (OkNteConfig_Game | null);
    Info?: (OkNteConfig_Info | null);
    Run?: (OkNteConfig_Run | null);
    Script?: (OkNteConfig_Script | null);
};
