/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * 可选的独立 OTA 增量包提示，供下载中心优先尝试。
 */
export type DeltaHint = {
    url: string;
    base_hash?: (string | null);
    base_version?: (string | null);
    content_hash?: (string | null);
    expected_size?: (number | null);
    format?: DeltaHint.format;
};
export namespace DeltaHint {
    export enum format {
        ZIP_DELTA = 'zip_delta',
        FULL_ARCHIVE = 'full_archive',
        RAW = 'raw',
    }
}
