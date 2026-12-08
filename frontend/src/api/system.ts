import { apiRequest } from "./client";

export interface SystemHealth {
  status: string;
  app: string;
  version: string;
}

export interface AccountShieldStatus {
  quiet_nursing_mode: boolean;
  emergency_global_mute: boolean;
  disconnect_lock: boolean;
  disconnect_reason?: string;
  global_send_per_min_limit: number;
  global_send_per_hour_limit: number;
  recent_min_count?: number;
  recent_hour_count?: number;
  updated_at?: string;
}

export interface SystemInfo {
  admin_user: string;
  version: string;
  runtime_context: {
    id: string;
    agent_id: string;
    qq_group_id: string | null;
    group_name: string;
    bot_group_role: string;
    active_phase: string;
    inherited_phases?: string[];
    scene_template: string;
    dynamic_schema: Record<string, unknown>;
  } | null;
  databases: {
    core: Record<string, unknown>;
    public_vec: Record<string, unknown>;
    private_vec: Record<string, unknown>;
  };
  settings_masked: Record<string, unknown>;
  account_shield?: AccountShieldStatus | null;
  v2_v3_reserved_slots: Record<string, Record<string, unknown>>;
}

export interface PreflightCheckItem {
  key: string;
  title: string;
  status: "pass" | "warn" | "fail";
  blocking: boolean;
  duration_ms: number;
  summary: string;
  details: Record<string, unknown>;
  remediation: string;
}

export interface PreflightResult {
  overall_status: "pass" | "warn" | "fail";
  blocking_count: number;
  checked_at: string;
  capabilities: {
    web_kb_ready: boolean;
    qq_capture_ready: boolean;
    ai_pipeline_ready: boolean;
    feishu_sync_ready?: boolean;
  };
  checks: PreflightCheckItem[];
}

export interface BackupEntry {
  filename: string;
  size_bytes: number;
  modified_at: string;
  created_at?: string;
  integrity_ok?: boolean;
}

export const systemApi = {
  health: () => apiRequest<SystemHealth>("/api/v1/system/health", { skipAuthRedirect: true }),
  info: () => apiRequest<SystemInfo>("/api/v1/system/info"),
  preflight: () => apiRequest<PreflightResult>("/api/v1/system/preflight-check", { method: "POST" }),
  updateSceneProfile: (payload: {
    profile_id?: string;
    scene_template: string;
    active_phase?: string;
    inherited_phases?: string[];
    dynamic_schema?: Record<string, unknown>;
  }) =>
    apiRequest<{ runtime_context: SystemInfo["runtime_context"]; updated_at: string }>(
      "/api/v1/system/scene-profile",
      { method: "PUT", body: JSON.stringify(payload) },
    ),
  listBackups: () =>
    apiRequest<{ last_backup: Record<string, unknown> | null; backups: BackupEntry[] }>(
      "/api/v1/system/backups",
    ),
  createBackup: () =>
    apiRequest<Record<string, unknown>>("/api/v1/system/backups", { method: "POST" }),
  getShield: () => apiRequest<AccountShieldStatus>("/api/v1/system/shield"),
  updateShield: (payload: {
    quiet_nursing_mode?: boolean;
    emergency_global_mute?: boolean;
    global_send_per_min_limit?: number;
    global_send_per_hour_limit?: number;
    clear_disconnect_lock?: boolean;
  }) =>
    apiRequest<AccountShieldStatus>("/api/v1/system/shield", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
};
