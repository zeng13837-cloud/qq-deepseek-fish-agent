import { apiRequest } from "./client";

export type QZoneFreedomMode = "DISABLED" | "CONFIRM_REQUIRED" | "OWNER_DIRECT_ALLOWED";
export type QZoneVisibilityMode = "SELF_ONLY" | "FRIENDS_ALL";

export interface QZoneSettingsResponse {
  freedom_mode: QZoneFreedomMode;
  default_visibility: QZoneVisibilityMode;
  allow_ai_rewrite: boolean;
  daily_post_limit: number;
  min_interval_minutes: number;
  default_tone_prompt: string;
  today_published_count: number;
  remaining_today: number;
  cooldown_remaining_sec: number;
  pending_confirm_count: number;
  onebot_connected: boolean;
}

export interface QZonePostItem {
  id: string;
  confirm_code: string;
  source_channel: string;
  source_prompt: string;
  content_text: string;
  media_paths: string[];
  media_filenames: string[];
  visibility_mode: QZoneVisibilityMode;
  freedom_mode: QZoneFreedomMode;
  ai_rewritten: boolean;
  status: string;
  qzone_tid: string;
  error_message: string | null;
  expires_at: string | null;
  published_at: string | null;
  created_at: string;
  updated_at: string;
  auto_downgrade_reason?: string;
}

export interface QZoneMaterialItem {
  id: string;
  title: string;
  excerpt: string;
  visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  topic_name?: string;
  sub_kind?: string;
  credibility_grade?: string;
  private_risk_warning: boolean;
  warning_label: string;
  updated_at: string;
}

export interface QZoneMaterialsResponse {
  insight_cards: QZoneMaterialItem[];
  github_repos: QZoneMaterialItem[];
  ai_biz_cases: QZoneMaterialItem[];
  group_essences: QZoneMaterialItem[];
}

export const qzoneApi = {
  getSettings: () => apiRequest<QZoneSettingsResponse>("/api/v1/qzone/settings"),
  listMaterials: (limit = 12) =>
    apiRequest<QZoneMaterialsResponse>(`/api/v1/qzone/materials?limit=${limit}`),
  updateSettings: (
    payload: Partial<{
      freedom_mode: QZoneFreedomMode;
      default_visibility: QZoneVisibilityMode;
      allow_ai_rewrite: boolean;
      daily_post_limit: number;
      min_interval_minutes: number;
      default_tone_prompt: string;
    }>,
  ) =>
    apiRequest<QZoneSettingsResponse>("/api/v1/qzone/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  listPosts: (status?: string) =>
    apiRequest<{ items: QZonePostItem[]; count: number }>(
      status
        ? `/api/v1/qzone/posts?status=${encodeURIComponent(status)}`
        : "/api/v1/qzone/posts",
    ),
  createPost: (payload: {
    contentText: string;
    useAiRewrite: boolean;
    visibilityMode: QZoneVisibilityMode;
    publishImmediately: boolean;
    images: File[];
    materialDocIds?: string[];
    confirmPrivateMaterial?: boolean;
  }) => {
    const fd = new FormData();
    fd.append("content_text", payload.contentText);
    fd.append("use_ai_rewrite", String(payload.useAiRewrite));
    fd.append("visibility_mode", payload.visibilityMode);
    fd.append("publish_immediately", String(payload.publishImmediately));
    fd.append("material_doc_ids_json", JSON.stringify(payload.materialDocIds || []));
    fd.append("confirm_private_material", String(Boolean(payload.confirmPrivateMaterial)));
    for (const file of payload.images) {
      fd.append("images", file);
    }
    return apiRequest<QZonePostItem>("/api/v1/qzone/posts", {
      method: "POST",
      body: fd,
    });
  },
  confirmPost: (postId: string) =>
    apiRequest<QZonePostItem>(`/api/v1/qzone/posts/${postId}/confirm`, {
      method: "POST",
    }),
  retryPost: (postId: string) =>
    apiRequest<QZonePostItem>(`/api/v1/qzone/posts/${postId}/retry`, {
      method: "POST",
    }),
  cancelPost: (postId: string) =>
    apiRequest<QZonePostItem>(`/api/v1/qzone/posts/${postId}/cancel`, {
      method: "POST",
    }),
  deletePost: (postId: string) =>
    apiRequest<{ deleted: boolean; post_id: string }>(`/api/v1/qzone/posts/${postId}`, {
      method: "DELETE",
    }),
};
