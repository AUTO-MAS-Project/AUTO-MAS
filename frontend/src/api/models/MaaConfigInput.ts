/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { MaaConfig_gameInput } from './MaaConfig_gameInput';
import type { MaaConfig_InfoInput } from './MaaConfig_InfoInput';
import type { MaaConfig_RunInput } from './MaaConfig_RunInput';
import type { MaaConfig_UpdateInput } from './MaaConfig_UpdateInput';
export type MaaConfigInput = {
    /**
     * 游戏与设备
     */
    game?: (MaaConfig_gameInput | null);
    Info?: (MaaConfig_InfoInput | null);
    Run?: (MaaConfig_RunInput | null);
    Update?: (MaaConfig_UpdateInput | null);
};

