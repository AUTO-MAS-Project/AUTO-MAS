/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { UiHintsMap } from './UiHintsMap';
import type { UiSection } from './UiSection';
import type { UiStep } from './UiStep';
import type { UiTablesList } from './UiTablesList';
export type GlobalConfig_plugin_ui = {
    readonly hints?: (UiHintsMap | null);
    readonly tables?: (UiTablesList | null);
    readonly steps?: (Array<UiStep> | null);
    readonly sections?: (Record<string, UiSection> | null);
};

