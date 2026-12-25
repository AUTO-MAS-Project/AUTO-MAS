/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { GeneralConfig_execution_session } from './GeneralConfig_execution_session';
import type { GeneralConfig_Game } from './GeneralConfig_Game';
import type { GeneralConfig_Info } from './GeneralConfig_Info';
import type { GeneralConfig_plugin_game } from './GeneralConfig_plugin_game';
import type { GeneralConfig_plugin_info } from './GeneralConfig_plugin_info';
import type { GeneralConfig_Run } from './GeneralConfig_Run';
import type { GeneralConfig_Script } from './GeneralConfig_Script';
import type { GeneralConfig_ui } from './GeneralConfig_ui';
export type GeneralConfig = {
    ui?: (GeneralConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (GeneralConfig_execution_session | null);
    /**
     * 游戏与设备
     */
    game?: (GeneralConfig_plugin_game | null);
    info?: (GeneralConfig_plugin_info | null);
    Game?: (GeneralConfig_Game | null);
    Info?: (GeneralConfig_Info | null);
    Run?: (GeneralConfig_Run | null);
    Script?: (GeneralConfig_Script | null);
};
