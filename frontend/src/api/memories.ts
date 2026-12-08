import { apiRequest } from "./client";

export type MemoryLayer = "L0_CORE" | "L1_PROFILE" | "L1_SOP";
export type MemoryCategory =
  | "PERSONA"
  | "PRIVACY_RULE"
  | "OWNER_PREF"
  | "MEMBER_PORTRAIT"
  | "SOP_RULE";

export interface CoreMemoryItem {
  id: string;
  visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
  memory_layer: MemoryLayer;
  category: MemoryCategory;
  title: string;
  content: string;
  token_count: number;
  priority: number;
  is_enabled: boolean;
  source_ref: string;
  current_version: number;
  updated_at: string;
}

export interface L0BudgetSummary {
  used_tokens: number;
  limit_tokens: number;
  remaining_tokens: number;
  is_warning: boolean;
  is_over_limit: boolean;
}

export interface CoreMemoryVersion {
  id: string;
  memory_id: string;
  version_no: number;
  content: string;
  priority: number;
  is_enabled: boolean;
  change_reason: string;
  snapshot_at: string;
}

export const memoriesApi = {
  list: (layer?: string) => {
    const qs = layer ? `?memory_layer=${encodeURIComponent(layer)}` : "";
    return apiRequest<{ items: CoreMemoryItem[]; count: number; l0_budget: L0BudgetSummary }>(
      `/api/v1/memories${qs}`,
    );
  },
  create: (payload: {
    title: string;
    content: string;
    memory_layer: MemoryLayer;
    category: MemoryCategory;
    visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
    priority: number;
    is_enabled: boolean;
    change_reason: string;
  }) =>
    apiRequest<{ item: CoreMemoryItem; l0_budget: L0BudgetSummary }>("/api/v1/memories", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  update: (
    memoryId: string,
    payload: Partial<{
      title: string;
      content: string;
      memory_layer: MemoryLayer;
      category: MemoryCategory;
      visibility_scope: "PUBLIC_GROUP" | "PRIVATE_OWNER";
      priority: number;
      is_enabled: boolean;
      change_reason: string;
    }>,
  ) =>
    apiRequest<{ item: CoreMemoryItem; l0_budget: L0BudgetSummary }>(
      `/api/v1/memories/${memoryId}`,
      { method: "PUT", body: JSON.stringify(payload) },
    ),
  remove: (memoryId: string) =>
    apiRequest<{ deleted: boolean; l0_budget: L0BudgetSummary }>(`/api/v1/memories/${memoryId}`, {
      method: "DELETE",
    }),
  versions: (memoryId: string) =>
    apiRequest<{ memory_id: string; versions: CoreMemoryVersion[] }>(
      `/api/v1/memories/${memoryId}/versions`,
    ),
  rollback: (memoryId: string, versionNo: number, changeReason = "") =>
    apiRequest<{ item: CoreMemoryItem; l0_budget: L0BudgetSummary }>(
      `/api/v1/memories/${memoryId}/rollback`,
      {
        method: "POST",
        body: JSON.stringify({ version_no: versionNo, change_reason: changeReason }),
      },
    ),
};
