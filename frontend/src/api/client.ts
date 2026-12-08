export interface ApiErrorDetail {
  code?: string;
  message?: string;
  latest_updated_at?: string;
  current_l0_tokens?: number;
  projected_l0_tokens?: number;
  limit?: number;
  [key: string]: unknown;
}

export class ApiError extends Error {
  status: number;
  detail: string | ApiErrorDetail;

  constructor(status: number, detail: string | ApiErrorDetail) {
    const msg =
      typeof detail === "string"
        ? detail
        : detail?.message || JSON.stringify(detail);
    super(msg);
    this.status = status;
    this.detail = detail;
  }
}

const TOKEN_KEY = "dfy_access_token";
const EXPIRES_AT_KEY = "dfy_token_expires_at";
const EMERGENCY_PREFIX = "dfy_emergency_draft:";

type DirtySnapshotProvider = () => {
  key: string;
  route: string;
  payload: unknown;
  expectedUpdatedAt?: string | null;
} | null;

const dirtyRegistry = new Set<DirtySnapshotProvider>();
let onUnauthorizedHandler: ((withDraft: boolean) => void) | null = null;

export function registerDirtyDraftProvider(fn: DirtySnapshotProvider): () => void {
  dirtyRegistry.add(fn);
  return () => {
    dirtyRegistry.delete(fn);
  };
}

export function setUnauthorizedHandler(fn: ((withDraft: boolean) => void) | null): void {
  onUnauthorizedHandler = fn;
}

export function flushAllDirtyDraftsToStorage(): boolean {
  let savedAny = false;
  for (const provider of dirtyRegistry) {
    try {
      const snap = provider();
      if (!snap) continue;
      localStorage.setItem(
        `${EMERGENCY_PREFIX}${snap.key}`,
        JSON.stringify({
          key: snap.key,
          route: snap.route,
          payload: snap.payload,
          expectedUpdatedAt: snap.expectedUpdatedAt ?? null,
          savedAt: new Date().toISOString(),
        }),
      );
      savedAny = true;
    } catch {
      // 忽略 localStorage 配额异常，防止阻断跳回登录页
    }
  }
  return savedAny;
}

export interface EmergencyDraftRecord<T = unknown> {
  key: string;
  route: string;
  payload: T;
  expectedUpdatedAt: string | null;
  savedAt: string;
}

export function readEmergencyDraft<T = unknown>(key: string): EmergencyDraftRecord<T> | null {
  try {
    const raw = localStorage.getItem(`${EMERGENCY_PREFIX}${key}`);
    return raw ? (JSON.parse(raw) as EmergencyDraftRecord<T>) : null;
  } catch {
    return null;
  }
}

export function clearEmergencyDraft(key: string): void {
  try {
    localStorage.removeItem(`${EMERGENCY_PREFIX}${key}`);
  } catch {
    // ignore
  }
}

export function listEmergencyDrafts(): EmergencyDraftRecord[] {
  const out: EmergencyDraftRecord[] = [];
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const k = localStorage.key(i);
      if (k && k.startsWith(EMERGENCY_PREFIX)) {
        const raw = localStorage.getItem(k);
        if (raw) out.push(JSON.parse(raw) as EmergencyDraftRecord);
      }
    }
  } catch {
    return out;
  }
  return out;
}

export function getStoredToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function saveStoredToken(token: string, expiresInSeconds: number): void {
  localStorage.setItem(TOKEN_KEY, token);
  localStorage.setItem(EXPIRES_AT_KEY, String(Date.now() + expiresInSeconds * 1000));
}

export function clearStoredToken(): void {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(EXPIRES_AT_KEY);
}

export function toChineseErrorMessage(raw: unknown, statusCode?: number): string {
  const text = raw instanceof Error ? raw.message : String(raw || "");
  const trimmed = text.trim();
  if (!trimmed || /failed to fetch|networkerror|load failed/i.test(trimmed)) {
    return "无法连接大肥鱼本地服务，请确认容器或后端进程已启动（可通过悬浮小窗使用 0-Token 离线诊断）。";
  }
  if (/aborterror|timeout|timed out/i.test(trimmed)) {
    return "请求响应超时，请稍后重试或检查本地网络与代理设置。";
  }
  if (/[\u4e00-\u9fff]/.test(trimmed) && !/Traceback \(most recent/i.test(trimmed)) {
    return trimmed;
  }
  if (statusCode === 401) return "管理员登录状态已过期，请重新登录（未保存草稿已自动抢救到本地）。";
  if (statusCode === 403) return "权限或双轨隔离校验拒绝该操作，请核对轨道归属与管理员权限。";
  if (statusCode === 404) return "请求的资源或接口路径不存在，请检查条目 ID 是否已被清理。";
  if (statusCode === 409) return "检测到版本冲突或重复运行中的任务，请刷新后再试。";
  if (statusCode === 422) return "输入参数或防爬校验未通过，请按提示补充内容。";
  if (statusCode === 429) return "触发 FinOps 预算熔断或限流保护，请前往 FinOps 台检查额度或切换 0-Token 模式。";
  if (statusCode && statusCode >= 500) {
    return "服务内部处理异常，已拦截英文堆栈；请打开右下角悬浮智能体执行 0-Token 故障定位。";
  }
  return "请求执行失败，请检查输入或借助悬浮智能体排查具体卡点。";
}

async function parseErrorDetail(res: Response): Promise<string | ApiErrorDetail> {
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    try {
      const data = (await res.json()) as {
        detail?: string | ApiErrorDetail;
        error?: { message_zh?: string; message?: string };
      };
      if (data.error?.message_zh) {
        return data.error.message_zh;
      }
      if (data.detail) {
        return typeof data.detail === "string"
          ? toChineseErrorMessage(data.detail, res.status)
          : data.detail;
      }
      return toChineseErrorMessage(res.statusText, res.status);
    } catch {
      return toChineseErrorMessage(res.statusText, res.status);
    }
  }
  const text = await res.text();
  return toChineseErrorMessage(text || res.statusText, res.status);
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit & { skipAuthRedirect?: boolean } = {},
): Promise<T> {
  const { skipAuthRedirect, headers: extraHeaders, ...rest } = options;
  const token = getStoredToken();
  const headers = new Headers(extraHeaders || {});
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (
    rest.body &&
    !(rest.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }

  let res: Response;
  try {
    res = await fetch(path, { ...rest, headers });
  } catch (err) {
    throw new ApiError(0, toChineseErrorMessage(err));
  }
  if (res.status === 401 && !skipAuthRedirect && !path.includes("/auth/login")) {
    const hasDraft = flushAllDirtyDraftsToStorage();
    clearStoredToken();
    onUnauthorizedHandler?.(hasDraft);
  }
  if (!res.ok) {
    const detail = await parseErrorDetail(res);
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export async function fetchProtectedBlob(
  path: string,
  options: RequestInit = {},
): Promise<{ blob: Blob; contentType: string }> {
  const token = getStoredToken();
  const headers = new Headers(options.headers || {});
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (
    options.body &&
    !(options.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }
  let res: Response;
  try {
    res = await fetch(path, { ...options, headers });
  } catch (err) {
    throw new ApiError(0, toChineseErrorMessage(err));
  }
  if (res.status === 401) {
    const hasDraft = flushAllDirtyDraftsToStorage();
    clearStoredToken();
    onUnauthorizedHandler?.(hasDraft);
  }
  if (!res.ok) {
    const detail = await parseErrorDetail(res);
    throw new ApiError(res.status, detail);
  }
  return {
    blob: await res.blob(),
    contentType: res.headers.get("content-type") || "application/octet-stream",
  };
}
