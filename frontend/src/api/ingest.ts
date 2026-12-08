import { apiRequest } from "./client";

export interface IngestStatusResponse {
  onebot: {
    connected: boolean;
    heartbeat_age_sec: number | null;
    [key: string]: unknown;
  };
  group_profile: {
    qq_group_id: string | null;
    group_name: string;
    bot_group_role: string;
    last_backfill_msg_id: string | null;
    last_backfill_time: string | null;
  } | null;
  backfill: Record<string, unknown>;
  pending_brief: Record<string, unknown>;
  totals: { raw_messages: number; raw_attachments: number };
}

export interface RawAttachment {
  id: string;
  raw_message_id: string;
  attachment_type: string;
  original_filename: string | null;
  file_size_bytes: number | null;
  local_rel_path: string | null;
  normalized_url: string | null;
  download_status: string;
  parse_status: string;
  extracted_text_md?: string | null;
  is_scanned_pdf?: boolean;
  scanned_page_ratio?: number;
}

export interface RawMessageItem {
  id: string;
  source_type: string;
  visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  onebot_message_id: string | null;
  sender_qq_id: string | null;
  sender_card_snapshot: string | null;
  custom_alias: string | null;
  display_sender?: string;
  plain_text: string;
  msg_timestamp: number | string;
  is_recalled: boolean | number;
  is_system_command: boolean | number;
  is_local_noise: boolean | number;
  status: string;
  screen_suggestion?: Record<string, unknown> | null;
  attachments: RawAttachment[];
}

export const ingestApi = {
  status: () => apiRequest<IngestStatusResponse>("/api/v1/ingest/status"),
  messages: (params: {
    status?: string;
    visibility_scope?: string;
    include_noise?: boolean;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.visibility_scope) qs.set("visibility_scope", params.visibility_scope);
    if (params.include_noise !== undefined) qs.set("include_noise", String(params.include_noise));
    qs.set("limit", String(params.limit ?? 50));
    qs.set("offset", String(params.offset ?? 0));
    return apiRequest<{ items: RawMessageItem[]; count: number }>(`/api/v1/ingest/messages?${qs}`);
  },
  backfill: () => apiRequest<Record<string, unknown>>("/api/v1/ingest/backfill", { method: "POST" }),
  scanGroupFiles: () =>
    apiRequest<Record<string, unknown>>("/api/v1/ingest/scan-group-files", { method: "POST" }),
  createNote: (payload: {
    title: string;
    content: string;
    visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  }) =>
    apiRequest<Record<string, unknown>>("/api/v1/ingest/notes", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  uploadFile: (file: File, visibilityScope: "PUBLIC_GROUP" | "PRIVATE_OWNER", note: string) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("visibility_scope", visibilityScope);
    fd.append("note", note);
    return apiRequest<Record<string, unknown>>("/api/v1/ingest/upload", {
      method: "POST",
      body: fd,
    });
  },
};
