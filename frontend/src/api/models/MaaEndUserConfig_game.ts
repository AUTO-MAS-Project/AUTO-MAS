/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { EmulatorExpect } from './EmulatorExpect';
export type MaaEndUserConfig_game = {
    /**
     * 升级时无法解析的目标，需重新选择
     */
    readonly unavailable_reason?: (string | null);
    /**
     * 游戏目标；@parent 继承托管，- 不订阅
     */
    game_id?: (string | '-' | '@parent' | null);
    /**
     * 当前配置的设备期望
     */
    readonly expect?: (EmulatorExpect | null);
    /**
     * 所选游戏的设备
     */
    device_id?: (string | null);
};
