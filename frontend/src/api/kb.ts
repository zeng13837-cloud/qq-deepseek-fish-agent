import { apiRequest } from "./client";
import type { RawAttachment, RawMessageItem } from "./ingest";

export type VisibilityScope = "PUBLIC_GROUP" | "PRIVATE_OWNER";

export interface KBDocSummary {
  id: string;
  visibility_scope: VisibilityScope;
  doc_kind: string;
  parent_doc_id: string | null;
  title: string;
  topic_name: string;
  tags: string[];
  maturity_status: string;
  sync_external_enabled: boolean;
  pipeline_step: number;
  chunk_strategy_id: string;
  phase?: string;
  status: string;
  current_version: number;
  feishu_sync_status?: "SYNCED" | "PENDING" | "FAILED" | "DELETED" | null;
  feishu_last_error?: string | null;
  feishu_synced_at?: string | null;
  feishu_node_id?: string | null;
  deleted_at: string | null;
  purge_after_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface KBDocDetail extends KBDocSummary {
  public_content_md: string;
  private_note_md: string;
  auto_saved_draft: Record<string, unknown> | null;
  dynamic_metadata: Record<string, unknown>;
  source_raw_msg_ids: string[];
  source_att_ids: string[];
  chunk_strategy_version: string;
  active_chunk_count: number;
  versions: Array<{
    id: string;
    version_no: number;
    title: string;
    content_md: string;
    change_summary: string;
    created_at: string;
  }>;
  external_syncs: Array<{
    id: string;
    adapter_name: string;
    visibility_scope?: VisibilityScope;
    external_space_id?: string;
    external_node_id?: string | null;
    sync_status: string;
    last_error: string | null;
    retry_count?: number;
    synced_at?: string | null;
    updated_at: string;
  }>;
}

export interface DualTrackSavePayload {
  title: string;
  public_content_md: string;
  private_note_md: string;
  visibility_scope: VisibilityScope;
  doc_kind: string;
  topic_name: string;
  tags: string[];
  maturity_status: string;
  source_raw_msg_ids: string[];
  source_att_ids: string[];
  dynamic_metadata: Record<string, unknown>;
  sync_external_enabled: boolean;
  chunk_strategy_id: string;
  chunk_strategy_version: string;
  expected_updated_at?: string | null;
}

export interface DocRelationEdge {
  id: string;
  visibility_scope: VisibilityScope;
  direction: "OUTBOUND" | "INBOUND" | string;
  relation_type: string;
  target_type: string;
  target_id: string;
  label: string;
  weight: number;
  created_at: string;
}

export interface KBChunkRow {
  id: number;
  chunk_uid: string;
  doc_id: string;
  visibility_scope: VisibilityScope;
  chunk_index: number;
  content: string;
  token_count: number;
  chunk_strategy_version: string;
}

export const kbApi = {
  list: (params: {
    visibility_scope?: string;
    doc_kind?: string;
    status?: string;
    sync_status?: string;
    include_recycle_bin?: boolean;
    q?: string;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params.visibility_scope) qs.set("visibility_scope", params.visibility_scope);
    if (params.doc_kind) qs.set("doc_kind", params.doc_kind);
    if (params.status) qs.set("status", params.status);
    if (params.sync_status) qs.set("sync_status", params.sync_status);
    if (params.include_recycle_bin) qs.set("include_recycle_bin", "true");
    if (params.q) qs.set("q", params.q);
    qs.set("limit", String(params.limit ?? 80));
    return apiRequest<{ items: KBDocSummary[]; count: number; total: number }>(
      `/api/v1/kb/documents?${qs}`,
    );
  },
  get: (docId: string) => apiRequest<KBDocDetail>(`/api/v1/kb/documents/${docId}`),
  create: (payload: DualTrackSavePayload) =>
    apiRequest<KBDocDetail>("/api/v1/kb/documents", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  update: (docId: string, payload: DualTrackSavePayload) =>
    apiRequest<KBDocDetail>(`/api/v1/kb/documents/${docId}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  autosave: (docId: string, draft: Record<string, unknown>, expectedUpdatedAt?: string | null) =>
    apiRequest<{ doc_id: string; saved_at: string; auto_saved_draft: Record<string, unknown> }>(
      `/api/v1/kb/documents/${docId}/autosave`,
      {
        method: "PATCH",
        body: JSON.stringify({ draft, expected_updated_at: expectedUpdatedAt ?? null }),
      },
    ),
  publish: (
    docId: string,
    payload: {
      strategy_id?: string;
      target_tokens?: number;
      overlap_tokens?: number;
      min_chunk_tokens?: number;
      change_summary?: string;
    },
  ) =>
    apiRequest<Record<string, unknown>>(`/api/v1/kb/documents/${docId}/publish`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  chunks: (docId: string) =>
    apiRequest<{ doc_id: string; chunks: KBChunkRow[]; count: number }>(
      `/api/v1/kb/documents/${docId}/chunks`,
    ),
  rawEvidence: (docId: string) =>
    apiRequest<{ doc_id: string; messages: RawMessageItem[]; attachments: RawAttachment[] }>(
      `/api/v1/kb/documents/${docId}/raw-evidence`,
    ),
  relations: (docId: string, publicOnly = false) =>
    apiRequest<{
      doc_id: string;
      title: string;
      visibility_scope: VisibilityScope;
      relations: DocRelationEdge[];
      count: number;
    }>(`/api/v1/kb/documents/${docId}/relations?public_only=${publicOnly}`),
  deprecate: (docId: string, reason: string) =>
    apiRequest<Record<string, unknown>>(`/api/v1/kb/documents/${docId}/deprecate`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  migrateVisibility: (docId: string, targetScope: VisibilityScope, confirmUpgrade: boolean) =>
    apiRequest<Record<string, unknown>>(`/api/v1/kb/documents/${docId}/migrate-visibility`, {
      method: "POST",
      body: JSON.stringify({ target_scope: targetScope, confirm_upgrade: confirmUpgrade }),
    }),
  recycle: (docId: string) =>
    apiRequest<Record<string, unknown>>(`/api/v1/kb/documents/${docId}/recycle`, {
      method: "POST",
    }),
  restore: (docId: string, republish: boolean) =>
    apiRequest<Record<string, unknown>>(`/api/v1/kb/documents/${docId}/restore`, {
      method: "POST",
      body: JSON.stringify({ republish }),
    }),
  purge: (docId: string, cascadePrivateChildren = false) =>
    apiRequest<Record<string, unknown>>(
      `/api/v1/kb/documents/${docId}/purge?cascade_private_children=${cascadePrivateChildren}`,
      { method: "DELETE" },
    ),
  retryExport: (docId: string) =>
    apiRequest<Record<string, unknown>>(`/api/v1/kb/documents/${docId}/export/retry`, {
      method: "POST",
    }),
};
