/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type QueueTimelineMissed = {
    /**
     * 队列ID
     */
    queueId: string;
    /**
     * timed / cycle
     */
    reason: string;
    /**
     * 计划时刻
     */
    plannedAt: string;
    /**
     * 定时班次的主机本地墙钟, 同计划的 plannedWall; 循环为空
     */
    plannedWall?: (string | null);
    /**
     * late（错过补跑窗口）/ blocked（桌面分身未连接，只见于旧版本写下的记录）/ error（派发出错）/ merged（并入后一班一起派发）
     */
    cause: string;
};
