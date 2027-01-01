/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { DeltaHint } from './DeltaHint';
import type { MirrorChyanHint } from './MirrorChyanHint';
/**
 * 文件需求；自定义 key 替代 URL 定位资源，内容身份仍按 rid、哈希、null 确定。
 */
export type DownloadRequest = {
    url: string;
    key?: (string | null);
    rid?: (string | null);
    content_hash?: (string | null);
    downloader?: ('auto' | 'builtin' | 'fluxdown' | null);
    display_name?: (string | null);
    category?: DownloadRequest.category;
    expected_size?: (number | null);
    archive_format?: DownloadRequest.archive_format;
    allow_incremental?: boolean;
    delta_hints?: Array<DeltaHint>;
    mirror_chyan?: (MirrorChyanHint | null);
    extra_mirrors?: Array<string>;
    priority?: DownloadRequest.priority;
    keep_as_baseline?: (boolean | null);
    baseline_channel?: ('stable' | 'prerelease' | null);
};
export namespace DownloadRequest {
    export enum category {
        SCRIPT = 'script',
        APP_UPDATE = 'app_update',
        UPDATER = 'updater',
        PLUGIN = 'plugin',
        TOOL = 'tool',
        OTHER = 'other',
    }
    export enum archive_format {
        AUTO = 'auto',
        ZIP = 'zip',
        RAW = 'raw',
    }
    export enum priority {
        FOREGROUND = 'foreground',
        PREFETCH = 'prefetch',
    }
}
