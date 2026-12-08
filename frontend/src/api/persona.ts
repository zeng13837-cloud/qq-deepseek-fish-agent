import { apiRequest } from "./client";

export type PersonaIntensity = "ADVISOR_ONLY" | "BALANCED" | "GENTLE_COMPANION";

export interface PrivatePersonaHistoryItem {
  version: number;
  style_intensity: PersonaIntensity;
  owner_nickname: string;
  updated_at?: string | null;
  reason: string;
}

export interface PrivatePersonaState {
  enabled: boolean;
  style_intensity: PersonaIntensity;
  owner_nickname: string;
  schedule_habits: string;
  emotional_taboos: string;
  companion_tone_notes: string;
  version: number;
  updated_at?: string | null;
  compiled_prompt: string;
  token_count: number;
  token_limit: number;
  is_over_limit: boolean;
  group_chat_zero_leak: boolean;
  history: PrivatePersonaHistoryItem[];
}

export type OwnerTriggerKind = "TASK_REMINDER" | "PROACTIVE_CHAT";
export type OwnerScheduleMode = "ONCE" | "CRON";

export interface OwnerScheduleItem {
  id: string;
  title: string;
  trigger_kind: OwnerTriggerKind;
  schedule_mode: OwnerScheduleMode;
  run_at_cst: string;
  cron_expr: string;
  topic_prompt: string;
  is_enabled: boolean;
  next_due_cst?: string | null;
  last_fired_at?: string | null;
  last_status: string;
  last_status_note?: string;
  last_message_preview?: string;
  created_source: string;
}

export interface DeferredWebNotice {
  id: string;
  schedule_id: string;
  title: string;
  trigger_kind: OwnerTriggerKind;
  reason: string;
  preview_text: string;
  created_at: string;
  ack: boolean;
}

export interface OwnerSchedulesResponse {
  items: OwnerScheduleItem[];
  pending_web_notices: DeferredWebNotice[];
  registered_triggers: string[];
  delivery_channel: string;
  master_qq_configured: boolean;
  onebot_connected: boolean;
  shield_paused: boolean;
  grace_policy: {
    task_reminder_grace_hours: number;
    proactive_chat_grace_hours: number;
  };
  last_reconciled_at?: string | null;
}

export interface AsrStatusResponse {
  preferred_route: "AUTO" | "CLOUD" | "LOCAL";
  private_prefer_local: boolean;
  private_strict_local: boolean;
  cloud_model: string;
  cloud_price_per_minute_cny: number;
  ffmpeg_preprocess_enabled: boolean;
  cloud_configured: boolean;
  local_configured: boolean;
  local_asr_base_url: string;
  local_proxy_bypassed: boolean;
  ffmpeg_available: boolean;
  updated_at?: string | null;
}

export interface AsrTestResponse {
  cloud?: { ok: boolean; status: string; message: string; http_status?: number };
  local?: { ok: boolean; status: string; message: string; http_status?: number; proxy_bypassed?: boolean };
  ffmpeg_available: boolean;
}

export const personaApi = {
  getPrivatePersona: () => apiRequest<PrivatePersonaState>("/api/v1/persona/private"),
  updatePrivatePersona: (body: {
    enabled?: boolean;
    style_intensity?: PersonaIntensity;
    owner_nickname?: string;
    schedule_habits?: string;
    emotional_taboos?: string;
    companion_tone_notes?: string;
    reason?: string;
  }) =>
    apiRequest<PrivatePersonaState>("/api/v1/persona/private", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  rollbackPrivatePersona: (version: number) =>
    apiRequest<PrivatePersonaState>(`/api/v1/persona/private/rollback/${version}`, {
      method: "POST",
    }),

  listSchedules: () => apiRequest<OwnerSchedulesResponse>("/api/v1/persona/schedules"),
  createSchedule: (body: {
    title: string;
    trigger_kind: OwnerTriggerKind;
    schedule_mode: OwnerScheduleMode;
    run_at_cst?: string;
    cron_expr?: string;
    topic_prompt?: string;
    is_enabled?: boolean;
  }) =>
    apiRequest<OwnerScheduleItem>("/api/v1/persona/schedules", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  patchSchedule: (
    scheduleId: string,
    body: { is_enabled?: boolean; title?: string; topic_prompt?: string },
  ) =>
    apiRequest<OwnerScheduleItem>(`/api/v1/persona/schedules/${encodeURIComponent(scheduleId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteSchedule: (scheduleId: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/persona/schedules/${encodeURIComponent(scheduleId)}`, {
      method: "DELETE",
    }),
  triggerSchedule: (scheduleId: string, simulatedDelayMinutes = 0) =>
    apiRequest<Record<string, unknown>>(
      `/api/v1/persona/schedules/${encodeURIComponent(scheduleId)}/trigger`,
      {
        method: "POST",
        body: JSON.stringify({ simulated_delay_minutes: simulatedDelayMinutes }),
      },
    ),
  reconcileSchedules: () =>
    apiRequest<{ checked_at: string; processed_count: number }>(
      "/api/v1/persona/schedules/reconcile",
      { method: "POST" },
    ),
  ackNotices: (noticeId?: string) =>
    apiRequest<{ acknowledged: number }>(
      `/api/v1/persona/schedules/notices/ack${noticeId ? `?notice_id=${encodeURIComponent(noticeId)}` : ""}`,
      { method: "POST" },
    ),

  getAsrStatus: () => apiRequest<AsrStatusResponse>("/api/v1/persona/asr"),
  updateAsrConfig: (body: {
    preferred_route?: "AUTO" | "CLOUD" | "LOCAL";
    private_prefer_local?: boolean;
    private_strict_local?: boolean;
    cloud_model?: string;
    cloud_price_per_minute_cny?: number;
    ffmpeg_preprocess_enabled?: boolean;
  }) =>
    apiRequest<AsrStatusResponse>("/api/v1/persona/asr", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  testAsr: (route: "ALL" | "CLOUD" | "LOCAL" = "ALL") =>
    apiRequest<AsrTestResponse>("/api/v1/persona/asr/test", {
      method: "POST",
      body: JSON.stringify({ route }),
    }),
};
