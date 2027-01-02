/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ExecutionSessionSpec } from './ExecutionSessionSpec';
export type ExecutionSessionFallback = {
    requested: ExecutionSessionSpec;
    reason?: ExecutionSessionFallback.reason;
};
export namespace ExecutionSessionFallback {
    export enum reason {
        MODE_CHANGED = 'mode_changed',
        PLATFORM_UNSUPPORTED = 'platform_unsupported',
    }
}
