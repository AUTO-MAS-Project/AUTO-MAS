/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TaskFinishedSnapshotItem } from './TaskFinishedSnapshotItem';
/**
 * 最近结束的运行，按结束先后排列，最多保留 10 次。
 */
export type TaskFinishedSnapshot = {
    tasks?: Array<TaskFinishedSnapshotItem>;
};
