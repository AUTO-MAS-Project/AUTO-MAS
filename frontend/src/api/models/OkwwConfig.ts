/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OkwwConfig_action } from './OkwwConfig_action';
import type { OkwwConfig_execution_session } from './OkwwConfig_execution_session';
import type { OkwwConfig_Game } from './OkwwConfig_Game';
import type { OkwwConfig_Info } from './OkwwConfig_Info';
import type { OkwwConfig_plugin_game } from './OkwwConfig_plugin_game';
import type { OkwwConfig_plugin_info } from './OkwwConfig_plugin_info';
import type { OkwwConfig_Run } from './OkwwConfig_Run';
import type { OkwwConfig_ui } from './OkwwConfig_ui';
export type OkwwConfig = {
    ui?: (OkwwConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (OkwwConfig_execution_session | null);
    game?: (OkwwConfig_plugin_game | null);
    action?: (OkwwConfig_action | null);
    info?: (OkwwConfig_plugin_info | null);
    Game?: (OkwwConfig_Game | null);
    Info?: (OkwwConfig_Info | null);
    Run?: (OkwwConfig_Run | null);
};
