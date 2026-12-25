/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { GeneralUserConfig_Data } from './GeneralUserConfig_Data';
import type { GeneralUserConfig_game } from './GeneralUserConfig_game';
import type { GeneralUserConfig_Info } from './GeneralUserConfig_Info';
import type { GeneralUserConfig_Notify } from './GeneralUserConfig_Notify';
import type { GeneralUserConfig_plugin_info } from './GeneralUserConfig_plugin_info';
import type { GeneralUserConfig_ui } from './GeneralUserConfig_ui';
export type GeneralUserConfig = {
    ui?: (GeneralUserConfig_ui | null);
    /**
     * 游戏与设备
     */
    game?: (GeneralUserConfig_game | null);
    info?: (GeneralUserConfig_plugin_info | null);
    Data?: (GeneralUserConfig_Data | null);
    Info?: (GeneralUserConfig_Info | null);
    Notify?: (GeneralUserConfig_Notify | null);
};
