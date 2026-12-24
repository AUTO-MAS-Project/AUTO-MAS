/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TaskSelectionNode } from './TaskSelectionNode';
export type TimelineStartIn = {
    /**
     * 和 /api/dispatch/start 一样的单入口要求树
     */
    tasks: Record<string, TaskSelectionNode>;
};
