/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { GeneralConfig_Game } from './GeneralConfig_Game';
import type { GeneralConfig_Info } from './GeneralConfig_Info';
import type { GeneralConfig_plugin_game } from './GeneralConfig_plugin_game';
import type { GeneralConfig_Run } from './GeneralConfig_Run';
import type { GeneralConfig_Script } from './GeneralConfig_Script';
import type { GeneralConfig_ui } from './GeneralConfig_ui';
export type GeneralConfig = {
    ui?: (GeneralConfig_ui | null);
    /**
     * 游戏与设备
     */
    game?: (GeneralConfig_plugin_game | null);
    Game?: (GeneralConfig_Game | null);
    Info?: (GeneralConfig_Info | null);
    Run?: (GeneralConfig_Run | null);
    Script?: (GeneralConfig_Script | null);
};

