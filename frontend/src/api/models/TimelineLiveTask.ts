/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelinePlace } from './TimelinePlace';
import type { TimelineSpan } from './TimelineSpan';
export type TimelineLiveTask = {
    /**
     * 任务 ID
     */
    taskId: string;
    /**
     * 队列 ID，直接跑托管时为空
     */
    queueId: (string | null);
    /**
     * 受理时刻
     */
    acceptedAt: string;
    /**
     * 原定几点，排过队的才有，比受理早
     */
    plannedAt?: (string | null);
    /**
     * 没有任务、只有脚本文件的队列，跑的是哪个文件，运行前的优先
     */
    scriptFile: (string | null);
    /**
     * 每一块在哪，键是运行树里托管节点的 ID；只跑脚本文件时是任务 ID
     */
    places: Record<string, TimelinePlace>;
    /**
     * 开跑和结束时刻，键是运行树里托管、账号节点的 ID
     */
    spans: Record<string, TimelineSpan>;
    /**
     * 轮到的时刻，键是运行树里托管节点的 ID；轮到第一个就是运行前脚本跑完了
     */
    turns: Record<string, string>;
};
