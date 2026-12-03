/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { WhimboxConfig_gameInput } from './WhimboxConfig_gameInput';
import type { WhimboxConfig_InfoInput } from './WhimboxConfig_InfoInput';
import type { WhimboxConfig_RunInput } from './WhimboxConfig_RunInput';
import type { WhimboxConfig_UpdateInput } from './WhimboxConfig_UpdateInput';
export type WhimboxConfigInput = {
    /**
     * 游戏与设备
     */
    game?: (WhimboxConfig_gameInput | null);
    Info?: (WhimboxConfig_InfoInput | null);
    Run?: (WhimboxConfig_RunInput | null);
    Update?: (WhimboxConfig_UpdateInput | null);
};

