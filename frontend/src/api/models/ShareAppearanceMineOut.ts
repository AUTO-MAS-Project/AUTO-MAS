/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ShareFileItem } from './ShareFileItem';
export type ShareAppearanceMineOut = {
    /**
     * 状态码
     */
    code?: number;
    /**
     * 操作状态
     */
    status?: string;
    /**
     * 操作消息
     */
    message?: string;
    /**
     * 当前账号在AUTO-MAS 数据中心上的全部外观
     */
    data?: Array<ShareFileItem>;
};
