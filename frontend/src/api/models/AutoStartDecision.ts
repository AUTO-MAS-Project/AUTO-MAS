/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type AutoStartDecision = {
    token: string;
    action: AutoStartDecision.action;
};
export namespace AutoStartDecision {
    export enum action {
        RUN = 'run',
        SKIP = 'skip',
    }
}
