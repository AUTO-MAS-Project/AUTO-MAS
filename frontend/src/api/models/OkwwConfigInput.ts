/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { OkwwConfig_actionInput } from './OkwwConfig_actionInput';
import type { OkwwConfig_GameInput } from './OkwwConfig_GameInput';
import type { OkwwConfig_InfoInput } from './OkwwConfig_InfoInput';
import type { OkwwConfig_plugin_gameInput } from './OkwwConfig_plugin_gameInput';
import type { OkwwConfig_RunInput } from './OkwwConfig_RunInput';
export type OkwwConfigInput = {
    game?: (OkwwConfig_plugin_gameInput | null);
    action?: (OkwwConfig_actionInput | null);
    Game?: (OkwwConfig_GameInput | null);
    Info?: (OkwwConfig_InfoInput | null);
    Run?: (OkwwConfig_RunInput | null);
};
