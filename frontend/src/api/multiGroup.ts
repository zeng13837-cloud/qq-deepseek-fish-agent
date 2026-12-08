import { apiRequest } from "./client";

export type GroupType = "INCUBATION" | "FILE_MANAGER" | "PUBLIC_OPERATION";
export type InboxIngestMode = "ALL_MESSAGES" | "FILES_AND_LINKS_ONLY" | "RADAR_OR_MANUAL_ONLY";
export type ModerationMode = "DISABLED" | "SHADOW_AUDIT" | "SEMI_AUTO_CONFIRM";
export type RuleType = "NEW_MEMBER" | "AD_SPAM" | "BANNED_WORD" | "FLOOD";
export type RiskLevel = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export interface GroupRuntimeConfig {
  group_type: GroupType;
  is_active: boolean;
  emergency_mute: boolean;
  inbox_ingest_mode: InboxIngestMode;
  daily_amount_limit_cny: number | null;
  daily_token_limit: number | null;
  max_reply_chars: number;
  humanize_delay_ms_min: number;
  humanize_delay_ms_max: number;
  allow_stranger_file_download: boolean;
  allow_deep_creative_qa: boolean;
  sensitive_words: string[];
  capabilities: {
    group_files_supported: boolean | null;
    can_manage_files: boolean | null;
    last_probed_at: string | null;
    probe_note: string;
  };
}

export interface GroupMountItem {
  id: string;
  agent_id: string;
  profile_id: string;
  source_group_id?: string;
  source_group_name?: string;
  target_group_id: string;
  target_phase: string;
  visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  access_mode: "READ_ONLY" | "READ_WRITE";
  is_enabled: boolean;
  created_at: string;
}

export interface MultiGroupProfile {
  profile_id: string;
  agent_id: string;
  qq_group_id: string;
  group_name: string;
  bot_group_role: string;
  active_phase: string;
  inherited_phases: string[];
  scene_template: string;
  at_trigger_mode: "ALL_COOLDOWN" | "MASTER_WHITELIST";
  at_cooldown_sec: number;
  whitelist_qq_ids: string[];
  runtime: GroupRuntimeConfig;
  moderation_mode: ModerationMode;
  mounts: GroupMountItem[];
  today_spend: {
    spent_amount_cny: number;
    spent_tokens: number;
    call_count: number;
  };
  last_backfill_time: number | null;
  updated_at: string;
}

export interface GroupListResponse {
  groups: MultiGroupProfile[];
  count: number;
  emergency_global_mute: boolean;
  quiet_nursing_mode: boolean;
}

export interface GroupFileSyncEntry {
  norm_key: string;
  att_id: string;
  file_id?: string;
  file_name: string;
  file_size_bytes: number;
  folder_name?: string;
  sync_state: string;
  previous_att_id?: string;
  previous_file_size_bytes?: number;
  linked_old_docs?: Array<{ doc_id: string; title: string; status: string; updated_at: string }>;
  linked_docs?: Array<{ doc_id: string; title: string; status: string; updated_at: string }>;
  needs_deprecate_confirm?: boolean;
  detected_at?: string;
}

export interface GroupFileReconciliationView {
  group_id: string;
  last_reconciled_at: string | null;
  added: GroupFileSyncEntry[];
  updated: GroupFileSyncEntry[];
  externally_deleted: GroupFileSyncEntry[];
  synced: GroupFileSyncEntry[];
  counts: {
    added: number;
    updated: number;
    externally_deleted: number;
    synced: number;
  };
}

export interface ModerationRuleItem {
  id: string;
  group_id: string;
  rule_type: RuleType;
  risk_level: RiskLevel;
  action_mode: string;
  config: Record<string, unknown>;
  is_enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface ModerationTicketItem {
  id: string;
  group_id: string;
  confirm_code: string;
  status: string;
  mod_action: string;
  payload: Record<string, unknown>;
  expires_at: string;
  executed_at: string | null;
  execution_result: string | null;
  created_at: string;
}

export interface ModerationOverviewResponse {
  config: {
    group_id: string;
    profile_id: string | null;
    mode: ModerationMode;
    unattended_auto_kick_forbidden: boolean;
    rule_count: number;
    audit_log_count: number;
    updated_at: string | null;
  };
  rules: ModerationRuleItem[];
  tickets: ModerationTicketItem[];
  audit_logs: Array<{
    id: string;
    group_id: string;
    user_id: string;
    rule_type: string;
    risk_level: string;
    mode: string;
    mod_action: string;
    reason: string;
    excerpt: string;
    created_at: string;
  }>;
}

export const multiGroupApi = {
  listGroups: () => apiRequest<GroupListResponse>("/api/v1/groups"),

  upsertGroup: (payload: {
    qq_group_id: string;
    group_name?: string;
    group_type: GroupType;
    at_trigger_mode?: "ALL_COOLDOWN" | "MASTER_WHITELIST";
    at_cooldown_sec?: number;
    whitelist_qq_ids?: string[];
    runtime_patch?: Partial<GroupRuntimeConfig>;
  }) =>
    apiRequest<{ group: MultiGroupProfile }>("/api/v1/groups", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  probeGroup: (groupId: string) =>
    apiRequest<{ group_id: string; connected: boolean; bot_group_role: string; capabilities: Record<string, unknown> }>(
      `/api/v1/groups/${encodeURIComponent(groupId)}/probe`,
      { method: "POST" },
    ),

  toggleEmergencyMute: (groupId: string, muted: boolean) =>
    apiRequest<{ scope: string; emergency_mute: boolean; message: string }>(
      "/api/v1/groups/emergency-mute",
      {
        method: "POST",
        body: JSON.stringify({ group_id: groupId, muted }),
      },
    ),

  listMounts: (sourceGroupId?: string) => {
    const qs = sourceGroupId ? `?source_group_id=${encodeURIComponent(sourceGroupId)}` : "";
    return apiRequest<{ items: GroupMountItem[]; count: number }>(`/api/v1/groups/mounts${qs}`);
  },

  setMount: (payload: {
    source_group_id: string;
    target_group_id: string;
    target_phase?: string;
    visibility_scope?: "PUBLIC_GROUP" | "PRIVATE_OWNER";
    access_mode?: "READ_ONLY" | "READ_WRITE";
    is_enabled?: boolean;
  }) =>
    apiRequest<{ item: GroupMountItem }>("/api/v1/groups/mounts", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  deleteMount: (mountId: string) =>
    apiRequest<{ deleted: boolean; mount_id: string }>(
      `/api/v1/groups/mounts/${encodeURIComponent(mountId)}`,
      { method: "DELETE" },
    ),

  getFileReconciliation: (groupId: string) =>
    apiRequest<GroupFileReconciliationView>(
      `/api/v1/groups/${encodeURIComponent(groupId)}/files/reconciliation`,
    ),

  reconcileFiles: (groupId: string) =>
    apiRequest<Record<string, unknown>>(
      `/api/v1/groups/${encodeURIComponent(groupId)}/files/reconcile`,
      { method: "POST" },
    ),

  confirmExternalDelete: (groupId: string, attId: string, docIds?: string[]) =>
    apiRequest<{ deprecated_doc_ids: string[]; deprecated_count: number }>(
      `/api/v1/groups/${encodeURIComponent(groupId)}/files/confirm-delete`,
      {
        method: "POST",
        body: JSON.stringify({ att_id: attId, doc_ids: docIds }),
      },
    ),

  confirmVersionSupersede: (groupId: string, oldDocId: string, newDocId?: string) =>
    apiRequest<{ status: string }>(
      `/api/v1/groups/${encodeURIComponent(groupId)}/files/confirm-supersede`,
      {
        method: "POST",
        body: JSON.stringify({ old_doc_id: oldDocId, new_doc_id: newDocId }),
      },
    ),

  getModerationOverview: (groupId: string) =>
    apiRequest<ModerationOverviewResponse>(
      `/api/v1/moderation/groups/${encodeURIComponent(groupId)}`,
    ),

  setModerationMode: (groupId: string, mode: ModerationMode) =>
    apiRequest<ModerationOverviewResponse["config"]>(
      `/api/v1/moderation/groups/${encodeURIComponent(groupId)}/mode`,
      {
        method: "PUT",
        body: JSON.stringify({ mode }),
      },
    ),

  createModerationRule: (payload: {
    group_id: string;
    rule_type: RuleType;
    risk_level: RiskLevel;
    config: Record<string, unknown>;
    is_enabled?: boolean;
  }) =>
    apiRequest<{ item: ModerationRuleItem }>("/api/v1/moderation/rules", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateModerationRule: (
    ruleId: string,
    payload: { risk_level?: RiskLevel; config?: Record<string, unknown>; is_enabled?: boolean },
  ) =>
    apiRequest<{ item: ModerationRuleItem }>(
      `/api/v1/moderation/rules/${encodeURIComponent(ruleId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      },
    ),

  deleteModerationRule: (ruleId: string) =>
    apiRequest<{ deleted: boolean }>(
      `/api/v1/moderation/rules/${encodeURIComponent(ruleId)}`,
      { method: "DELETE" },
    ),

  confirmModerationTicket: (ticketId: string) =>
    apiRequest<{ executed: boolean; status: string; message: string }>(
      `/api/v1/moderation/tickets/${encodeURIComponent(ticketId)}/confirm`,
      { method: "POST" },
    ),

  cancelModerationTicket: (ticketId: string) =>
    apiRequest<{ changed: boolean; message: string }>(
      `/api/v1/moderation/tickets/${encodeURIComponent(ticketId)}/cancel`,
      { method: "POST" },
    ),
};
