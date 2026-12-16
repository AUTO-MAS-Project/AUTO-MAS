/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { GameDeviceEntry_action } from './GameDeviceEntry_action';
import type { GameDeviceEntry_info } from './GameDeviceEntry_info';
import type { GameDeviceEntry_ui } from './GameDeviceEntry_ui';
export type GameDeviceEntryDocument = {
    ui?: (GameDeviceEntry_ui | null);
    /**
     * 设备信息
     */
    info?: (GameDeviceEntry_info | null);
    /**
     * 设备操作
     */
    action?: (GameDeviceEntry_action | null);
};
