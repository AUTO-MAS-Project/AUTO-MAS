/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { SrcConfig_action } from './SrcConfig_action';
import type { SrcConfig_execution_session } from './SrcConfig_execution_session';
import type { SrcConfig_game } from './SrcConfig_game';
import type { SrcConfig_Info } from './SrcConfig_Info';
import type { SrcConfig_plugin_info } from './SrcConfig_plugin_info';
import type { SrcConfig_Run } from './SrcConfig_Run';
import type { SrcConfig_ui } from './SrcConfig_ui';
import type { SrcConfig_Update } from './SrcConfig_Update';
export type SrcConfig = {
    ui?: (SrcConfig_ui | null);
    /**
     * 执行会话
     */
    execution_session?: (SrcConfig_execution_session | null);
    /**
     * 游戏与设备
     */
    game?: (SrcConfig_game | null);
    /**
     * 原生配置操作
     */
    action?: (SrcConfig_action | null);
    info?: (SrcConfig_plugin_info | null);
    Update?: (SrcConfig_Update | null);
    Info?: (SrcConfig_Info | null);
    Run?: (SrcConfig_Run | null);
};
