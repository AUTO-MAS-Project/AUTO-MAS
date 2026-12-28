/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type LogPreviewIn = {
    scriptId: string;
    mode: LogPreviewIn.mode;
    lines: number;
    logPathFormat?: (string | null);
};
export namespace LogPreviewIn {
    export enum mode {
        HEAD = 'head',
        TAIL = 'tail',
    }
}
