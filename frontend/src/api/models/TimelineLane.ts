/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { LaneKind } from './LaneKind';
export type TimelineLane = {
    /**
     * 行标识
     */
    id: string;
    /**
     * 哪一类行
     */
    kind: LaneKind;
    /**
     * 模拟器名、会话用户名或自己改的名字；空值由页面按哪一类叫
     */
    name: string;
    /**
     * 名字是不是自己改的
     */
    custom: boolean;
};
