import { OpenAPI } from '@/api/core/OpenAPI'
import { request as __request } from '@/api/core/request'

export type DownloadState =
  | 'not_found'
  | 'pending'
  | 'running'
  | 'retrying'
  | 'succeeded'
  | 'failed'
  | 'cancelling'
  | 'cancelled'

export type DownloadMode = 'full' | 'ota_delta' | 'range_zip' | 'cache_hit'
export type DownloadPriority = 'foreground' | 'prefetch'

export interface DownloadTaskSnapshot {
  url: string
  key: string | null
  identity_type: 'rid' | 'hash' | 'null'
  identity: string | null
  generation: string | null
  state: DownloadState
  path: string | null
  error_code: string | null
  writer_unconfirmed: boolean
  downloaded: number
  total: number
  speed: number
  display_name: string | null
  category: string
  priority: DownloadPriority
  mode: DownloadMode
  engine: string
  active_mirror: string | null
  rate_limit_kbps: number
  failover_count: number
  resumed_bytes: number
  saved_bytes: number
  stage_detail: string
  trace: string[]
  owners: string[]
  updated_at: number
}

export interface MirrorStatusItem {
  id: string
  name: string
  category: 'official' | 'sync' | 'reverse_proxy' | 'credential'
  enabled: boolean
  requires_hash: boolean
  ttfb_ms: number | null
  ewma_bw_bps: number | null
  supports_range: boolean | null
  success_rate: number
  success_count: number
  failure_count: number
  circuit_open: boolean
  circuit_remaining_s: number
  last_reason: string
  updated_at: number
  scores: {
    range_zip: number
    fluxdown: number
    httpx_full: number
  }
}

export interface MirrorStatusSummary {
  network_fingerprint: string
  probe_engine?: 'runtime' | 'fallback'
  mirrors: MirrorStatusItem[]
}

export interface BaselineEntrySummary {
  key: string
  channel: 'stable' | 'prerelease'
  size: number
  sha256: string
  version: string | null
  updated_at: number
}

export interface DownloadStorageSummary {
  cache_bytes: number
  cache_files: number
  cache_limit_mb: number
  baseline_bytes: number
  baseline_count: number
  baseline_limit_mb: number
  baselines: BaselineEntrySummary[]
}

export interface PrefetchRateLimitConfig {
  enabled: boolean
  limit_kbps: number
  active_limit_kbps: number
}

export interface DownloadOverviewPayload {
  tasks: DownloadTaskSnapshot[]
  active_count: number
  total_count: number
  total_speed: number
  rate_limit: PrefetchRateLimitConfig
  mirrors: MirrorStatusSummary
  storage: DownloadStorageSummary
}

interface ApiEnvelope<T> {
  code: number
  status: string
  message: string
  data: T
}

export const downloadCenterApi = {
  getOverview: (): Promise<ApiEnvelope<DownloadOverviewPayload>> =>
    Promise.resolve(
      __request<ApiEnvelope<DownloadOverviewPayload>>(OpenAPI, {
        method: 'GET',
        url: '/api/download/overview',
      })
    ),

  promote: (reference: { key?: string | null; url?: string | null }): Promise<ApiEnvelope<unknown>> =>
    Promise.resolve(
      __request<ApiEnvelope<unknown>>(OpenAPI, {
        method: 'POST',
        url: '/api/download/promote',
        body: reference.key ? { key: reference.key } : { url: reference.url },
        mediaType: 'application/json',
      })
    ),

  cancel: (reference: { key?: string | null; url?: string | null }): Promise<ApiEnvelope<unknown>> =>
    Promise.resolve(
      __request<ApiEnvelope<unknown>>(OpenAPI, {
        method: 'POST',
        url: '/api/download/cancel',
        body: reference.key ? { key: reference.key } : { url: reference.url },
        mediaType: 'application/json',
      })
    ),

  retry: (reference: { key?: string | null; url?: string | null }): Promise<ApiEnvelope<unknown>> =>
    Promise.resolve(
      __request<ApiEnvelope<unknown>>(OpenAPI, {
        method: 'POST',
        url: '/api/download/retry',
        body: reference.key ? { key: reference.key } : { url: reference.url },
        mediaType: 'application/json',
      })
    ),

  clearFinished: (): Promise<ApiEnvelope<{ removed: number }>> =>
    Promise.resolve(
      __request<ApiEnvelope<{ removed: number }>>(OpenAPI, {
        method: 'POST',
        url: '/api/download/clear-finished',
      })
    ),

  updateRateLimit: (
    enabled: boolean,
    limit_kbps: number
  ): Promise<ApiEnvelope<PrefetchRateLimitConfig>> =>
    Promise.resolve(
      __request<ApiEnvelope<PrefetchRateLimitConfig>>(OpenAPI, {
        method: 'POST',
        url: '/api/download/settings',
        body: { enabled, limit_kbps },
        mediaType: 'application/json',
      })
    ),

  probeMirrors: (
    include_mirrorchyan = true
  ): Promise<ApiEnvelope<{ results: unknown[]; status: MirrorStatusSummary }>> =>
    Promise.resolve(
      __request<ApiEnvelope<{ results: unknown[]; status: MirrorStatusSummary }>>(OpenAPI, {
        method: 'POST',
        url: '/api/download/mirrors/probe',
        body: { include_mirrorchyan },
        mediaType: 'application/json',
      })
    ),

  pruneStorage: (
    include_cache: boolean,
    include_baselines: boolean
  ): Promise<
    ApiEnvelope<{
      freed_cache_bytes: number
      freed_baseline_bytes: number
      storage: DownloadStorageSummary
    }>
  > =>
    Promise.resolve(
      __request<
        ApiEnvelope<{
          freed_cache_bytes: number
          freed_baseline_bytes: number
          storage: DownloadStorageSummary
        }>
      >(OpenAPI, {
        method: 'POST',
        url: '/api/download/storage/prune',
        body: { include_cache, include_baselines },
        mediaType: 'application/json',
      })
    ),
}
