/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { LayoutNodeOut } from './LayoutNodeOut';
import type { PanelComponentArtifact } from './PanelComponentArtifact';
export type PanelArtifactInfo = {
    entry?: (string | null);
    panelApi: number;
    styles?: Array<string>;
    components?: Record<string, PanelComponentArtifact>;
    layout?: Array<LayoutNodeOut>;
};
