import { KeyRound, ShieldCheck } from "lucide-react";
import { type FormEvent, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ApiError, listEmergencyDrafts } from "../api/client";
import { useAuth } from "../hooks/useAuth";

export function LoginPage() {
  const { login, expiredBanner } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const state = (location.state as { from?: string; expiredWithDraft?: boolean } | null) || null;
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const emergencyDrafts = listEmergencyDrafts();

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      await login(username.trim(), password);
      const target = state?.from && state.from !== "/login" ? state.from : "/overview";
      navigate(target, { replace: true });
    } catch (err) {
      if (err instanceof ApiError) {
        setError(typeof err.detail === "string" ? err.detail : err.message);
      } else {
        setError("登录失败，请确认本地后端服务已启动");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      style={{ background: "var(--bg-accent-soft)" }}
      className="flex min-h-screen items-center justify-center p-4"
    >
      <div className="dfy-surface w-full max-w-md rounded-xl border border-violet-200 bg-white p-6 shadow-md">
        <div className="mb-5 flex items-center gap-3 border-b border-slate-100 pb-4">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-fuchsia-500 to-violet-600 text-white">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-lg font-bold text-slate-900">大肥鱼 V2 双轨白盒工作台</h1>
            <p className="text-xs text-slate-500">单管理员安全鉴权登录（粉紫日常驾驶舱）</p>
          </div>
        </div>

        {(expiredBanner || state?.expiredWithDraft || emergencyDrafts.length > 0) && (
          <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
            <div className="font-semibold">登录状态已过期，已安全保护您的本地编辑状态</div>
            {emergencyDrafts.length > 0 && (
              <div className="mt-1">
                检测到 {emergencyDrafts.length} 份待恢复草稿，重新登录后返回对应页面即可一键恢复。
              </div>
            )}
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="mb-4 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700"
          >
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="admin-user" className="mb-1 block text-xs font-medium text-slate-700">
              管理员用户名
            </label>
            <input
              id="admin-user"
              type="text"
              required
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-violet-600 focus:outline-none focus:ring-2 focus:ring-violet-600/20"
            />
          </div>
          <div>
            <label htmlFor="admin-pass" className="mb-1 block text-xs font-medium text-slate-700">
              管理员密码
            </label>
            <input
              id="admin-pass"
              type="password"
              required
              placeholder="对应 deploy/.env 中 WEB_ADMIN_PASSWORD"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-violet-600 focus:outline-none focus:ring-2 focus:ring-violet-600/20"
            />
          </div>

          <button
            type="submit"
            disabled={submitting}
            className="flex w-full items-center justify-center gap-2 rounded-md bg-gradient-to-r from-fuchsia-600 to-violet-600 px-4 py-2 text-sm font-medium text-white hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <KeyRound className="h-4 w-4" />
            <span>{submitting ? "正在校验..." : "进入大肥鱼驾驶舱"}</span>
          </button>
        </form>
      </div>
    </div>
  );
}
