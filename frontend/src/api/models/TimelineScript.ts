/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { TimelineUser } from './TimelineUser';
export type TimelineScript = {
    /**
     * 托管ID
     */
    id: string;
    /**
     * 托管名称
     */
    name: string;
    /**
     * 配置类型名
     */
    type: string;
    /**
     * 默认放哪一行，空值表示没选模拟器
     */
    lane: (string | null);
    /**
     * 能放的行
     */
    lanes: Array<string>;
    /**
     * 没开「允许并行托管」，和别的同样没开的不管在哪行都一个个来
     */
    takesTurns: boolean;
    /**
     * 账号，按托管里的顺序
     */
    users: Array<TimelineUser>;
    /**
     * 近几次跑成的用时中位数，折算成启用的账号全跑一遍，整分钟；没跑成过为空值
     */
    estimateMinutes: (number | null);
};
