/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { DeviceStatus } from './DeviceStatus';
export type LDPlayerDevice_info = {
    /**
     * 多开序号
     */
    readonly index?: (string | null);
    /**
     * 实例名称
     */
    readonly name?: (string | null);
    /**
     * 实例状态
     */
    readonly status?: (DeviceStatus | null);
    /**
     * ADB 连接地址
     */
    readonly adb_address?: (string | null);
    /**
     * 历史设备槽位，不再参与设备身份分配
     */
    readonly slot?: (number | null);
};

