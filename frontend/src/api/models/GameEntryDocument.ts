/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { GameEntry_action } from './GameEntry_action';
import type { GameEntry_devicesCollection } from './GameEntry_devicesCollection';
import type { GameEntry_info } from './GameEntry_info';
import type { GameEntry_ui } from './GameEntry_ui';
export type GameEntryDocument = {
    ui?: (GameEntry_ui | null);
    /**
     * 游戏信息
     */
    info?: (GameEntry_info | null);
    /**
     * 游戏操作
     */
    action?: (GameEntry_action | null);
    devices?: GameEntry_devicesCollection;
};
