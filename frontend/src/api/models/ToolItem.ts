/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { FrontendSurfaceMount } from './FrontendSurfaceMount';
import type { TagItem } from './TagItem';
export type ToolItem = {
    configUid?: (string | null);
    pluginId: string;
    toolType?: (string | null);
    legacyPanel?: (FrontendSurfaceMount | null);
    title: string;
    tag?: (TagItem | null);
};
