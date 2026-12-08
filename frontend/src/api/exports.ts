import { apiRequest } from "./client";
import type { VisibilityScope } from "./kb";

export interface FeishuFailedItem {
  doc_id: string;
  title: string;
  doc_status: string;
  visibility_scope: VisibilityScope;
  external_space_id: string;
  external_node_id: string;
  last_error: string | null;
  retry_count: number;
  updated_at: string;
}

export interface FeishuSyncStatusResponse {
  adapter_name: string;
  runtime_enabled: boolean;
  env_default_enabled: boolean;
  credentials_configured: boolean;
  missing_env_vars: string[];
  space_isolation_valid: boolean;
  masked_config: {
    app_id: string;
    app_secret: string;
    public_space_id: string;
    private_space_id: string;
    max_attachment_mb: number;
  };
  mapping_counts: {
    SYNCED: number;
    PENDING: number;
    FAILED: number;
    DELETED: number;
  };
  queue_stats: {
    queued: number;
    running: number;
    succeeded: number;
    failed: number;
  };
  backfill_pending_count: number;
  failed_items: FeishuFailedItem[];
}

export interface FeishuTestConnectionResponse {
  ok: boolean;
  public_ok: boolean;
  private_ok: boolean;
  public_space: { space_id: string; name: string } | null;
  private_space: { space_id: string; name: string } | null;
  error: string | null;
  latency_ms: number;
}

export const exportsApi = {
  getFeishuStatus(): Promise<FeishuSyncStatusResponse> {
    return apiRequest("/api/v1/exports/feishu/status");
  },

  toggleFeishu(enabled: boolean): Promise<FeishuSyncStatusResponse> {
    return apiRequest("/api/v1/exports/feishu/toggle", {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    });
  },

  testFeishuConnection(): Promise<FeishuTestConnectionResponse> {
    return apiRequest("/api/v1/exports/feishu/test-connection", {
      method: "POST",
    });
  },

  backfillFeishu(payload?: {
    visibility_scope?: VisibilityScope | null;
    limit?: number;
  }): Promise<{ enqueued_count: number; doc_ids: string[] }> {
    return apiRequest("/api/v1/exports/feishu/backfill", {
      method: "POST",
      body: JSON.stringify(payload ?? {}),
    });
  },

  retryFailedFeishu(docIds?: string[]): Promise<{ retried_count: number; doc_ids: string[] }> {
    return apiRequest("/api/v1/exports/feishu/retry-failed", {
      method: "POST",
      body: JSON.stringify({ doc_ids: docIds ?? null }),
    });
  },
};
