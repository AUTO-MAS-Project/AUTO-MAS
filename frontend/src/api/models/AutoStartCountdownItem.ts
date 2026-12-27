/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TaskTriggerReason } from './TaskTriggerReason';
export type AutoStartCountdownItem = {
    token: string;
    name: string;
    trigger: TaskTriggerReason;
    remaining: number;
    duration: number;
};
