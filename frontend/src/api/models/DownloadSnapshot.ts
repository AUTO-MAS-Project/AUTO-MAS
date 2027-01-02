/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * 下载中心的可重复读取快照，不消费背景结果。
 */
export type DownloadSnapshot = {
    url: string;
    key?: (string | null);
    identity_type: DownloadSnapshot.identity_type;
    identity: (string | null);
    generation?: (string | null);
    state: DownloadSnapshot.state;
    path?: (string | null);
    error_code?: (string | null);
    writer_unconfirmed?: boolean;
    downloaded?: number;
    total?: number;
    speed?: number;
    display_name?: (string | null);
    category?: string;
    priority?: DownloadSnapshot.priority;
    mode?: DownloadSnapshot.mode;
    engine?: string;
    active_mirror?: (string | null);
    rate_limit_kbps?: number;
    failover_count?: number;
    resumed_bytes?: number;
    saved_bytes?: number;
    stage_detail?: string;
    trace?: Array<string>;
    owners?: Array<string>;
    updated_at?: number;
};
export namespace DownloadSnapshot {
    export enum identity_type {
        RID = 'rid',
        HASH = 'hash',
        NULL = 'null',
    }
    export enum state {
        NOT_FOUND = 'not_found',
        PENDING = 'pending',
        RUNNING = 'running',
        RETRYING = 'retrying',
        SUCCEEDED = 'succeeded',
        FAILED = 'failed',
        CANCELLING = 'cancelling',
        CANCELLED = 'cancelled',
    }
    export enum priority {
        FOREGROUND = 'foreground',
        PREFETCH = 'prefetch',
    }
    export enum mode {
        FULL = 'full',
        OTA_DELTA = 'ota_delta',
        RANGE_ZIP = 'range_zip',
        CACHE_HIT = 'cache_hit',
    }
}
