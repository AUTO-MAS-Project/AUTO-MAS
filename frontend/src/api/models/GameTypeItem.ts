/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ComponentHint } from './ComponentHint';
import type { JsonValue } from './JsonValue';
export type GameTypeItem = {
    type: string;
    name: string;
    configType: string;
    kind: string;
    pluginName: string;
    defaults: Record<string, (JsonValue | null)>;
    hints: Array<ComponentHint>;
};
