/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ModAvdGame_action } from './ModAvdGame_action';
import type { ModAvdGame_creation } from './ModAvdGame_creation';
import type { ModAvdGame_devicesCollection } from './ModAvdGame_devicesCollection';
import type { ModAvdGame_info } from './ModAvdGame_info';
import type { ModAvdGame_ui } from './ModAvdGame_ui';
export type ModAvdGameDocument = {
    ui?: (ModAvdGame_ui | null);
    info?: (ModAvdGame_info | null);
    action?: (ModAvdGame_action | null);
    creation?: (ModAvdGame_creation | null);
    devices?: ModAvdGame_devicesCollection;
};

