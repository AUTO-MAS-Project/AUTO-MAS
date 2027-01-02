/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { EmulatorExpect } from './EmulatorExpect';
export type MaaEndConfig_plugin_game = {
    /**
     * 升级时无法解析的目标，需重新选择
     */
    readonly unavailable_reason?: (string | null);
    /**
     * 游戏目标；- 表示未选择
     */
    game_id?: (string | null);
    /**
     * 当前配置的设备期望
     */
    readonly expect?: (EmulatorExpect | null);
    /**
     * 所选游戏的设备
     */
    device_id?: (string | null);
};
