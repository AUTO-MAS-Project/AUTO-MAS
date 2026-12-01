/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ModAvdDevice_action } from './ModAvdDevice_action';
import type { ModAvdDevice_details } from './ModAvdDevice_details';
import type { ModAvdDevice_info } from './ModAvdDevice_info';
import type { ModAvdDevice_installation } from './ModAvdDevice_installation';
import type { ModAvdDevice_ui } from './ModAvdDevice_ui';
export type ModAvdDeviceDocument = {
    ui?: (ModAvdDevice_ui | null);
    info?: (ModAvdDevice_info | null);
    /**
     * 设备操作
     */
    action?: (ModAvdDevice_action | null);
    /**
     * 应用安装
     */
    installation?: (ModAvdDevice_installation | null);
    readonly details?: (ModAvdDevice_details | null);
};

