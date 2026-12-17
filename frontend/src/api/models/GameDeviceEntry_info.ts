/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { DeviceStatus } from './DeviceStatus';
export type GameDeviceEntry_info = {
    /**
     * 集合生命周期内与 UUID 唯一绑定的编号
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
};
