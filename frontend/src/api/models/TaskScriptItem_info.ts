/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ExecutionSessionFallback } from './ExecutionSessionFallback';
import type { ExecutionSessionSpec } from './ExecutionSessionSpec';
import type { TaskParamValue_Output } from './TaskParamValue_Output';
export type TaskScriptItem_info = {
    execution_session?: (ExecutionSessionSpec | null);
    execution_session_fallback?: (ExecutionSessionFallback | null);
    script_id?: (string | null);
    script_type?: (string | null);
    name?: (string | null);
    status?: (string | null);
    params?: (Record<string, TaskParamValue_Output> | null);
    readonly result?: (string | null);
};
