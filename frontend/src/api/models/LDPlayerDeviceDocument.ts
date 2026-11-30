/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { LDPlayerDevice_action } from './LDPlayerDevice_action';
import type { LDPlayerDevice_info } from './LDPlayerDevice_info';
import type { LDPlayerDevice_installation } from './LDPlayerDevice_installation';
import type { LDPlayerDevice_ui } from './LDPlayerDevice_ui';
export type LDPlayerDeviceDocument = {
    ui?: (LDPlayerDevice_ui | null);
    info?: (LDPlayerDevice_info | null);
    /**
     * 设备操作
     */
    action?: (LDPlayerDevice_action | null);
    /**
     * 应用安装
     */
    installation?: (LDPlayerDevice_installation | null);
};

