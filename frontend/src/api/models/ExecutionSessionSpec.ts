/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ExecutionSessionSpec = {
    kind?: ExecutionSessionSpec.kind;
    channel_id?: (string | null);
};
export namespace ExecutionSessionSpec {
    export enum kind {
        MAIN = 'main',
        CHILD_SESSION = 'child_session',
        LOCAL_USER = 'local_user',
    }
}
