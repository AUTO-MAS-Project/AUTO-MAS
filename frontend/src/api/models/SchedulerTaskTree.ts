/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { SchedulerSessionHint } from './SchedulerSessionHint';
import type { TaskItem_current } from './TaskItem_current';
import type { TaskItem_execution } from './TaskItem_execution';
import type { TaskItem_info } from './TaskItem_info';
import type { TaskItem_scriptsCollection } from './TaskItem_scriptsCollection';
import type { TaskItem_ui } from './TaskItem_ui';
/**
 * 只扩展调度 HTTP/WS 的输出，不扩展插件可以读取或构造的 TaskScriptItem。
 */
export type SchedulerTaskTree = {
    ui?: (TaskItem_ui | null);
    info?: (TaskItem_info | null);
    execution?: (TaskItem_execution | null);
    current?: (TaskItem_current | null);
    scripts?: TaskItem_scriptsCollection;
    sessionHints?: Record<string, SchedulerSessionHint>;
};
