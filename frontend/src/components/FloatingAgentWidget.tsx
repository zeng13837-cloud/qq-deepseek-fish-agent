import {
  Activity,
  Bot,
  CheckCircle2,
  ClipboardList,
  Compass,
  GripHorizontal,
  Maximize2,
  Minimize2,
  Minus,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
  WifiOff,
  X,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
  type FloatingActionRoute,
  type FloatingChatResponse,
  type FloatingFaultReport,
  type FloatingGovernanceAudit,
  type FloatingStatusResponse,
  floatingAgentApi,
} from "../api/floatingAgent";

interface WidgetGeometry {
  open: boolean;
  minimized: boolean;
  x: number;
  y: number;
  width: number;
  height: number;
}

interface WidgetMessage {
  id: string;
  role: "USER" | "ASSISTANT";
  text: string;
  degraded?: boolean;
  zeroTokenOffline?: boolean;
  fixActions?: FloatingActionRoute[];
  faultReport?: FloatingFaultReport;
  governance?: FloatingGovernanceAudit;
}

const GEOMETRY_KEY = "dfy_floating_agent_geom_v2";
const SESSION_ID = "global_floating";

function defaultGeometry(): WidgetGeometry {
  if (typeof window === "undefined") {
    return { open: false, minimized: false, x: 24, y: 80, width: 410, height: 540 };
  }
  const w = Math.min(420, Math.max(320, window.innerWidth - 32));
  const h = Math.min(560, Math.max(380, window.innerHeight - 96));
  return {
    open: false,
    minimized: false,
    x: Math.max(16, window.innerWidth - w - 24),
    y: Math.max(64, window.innerHeight - h - 24),
    width: w,
    height: h,
  };
}

function clampGeometry(g: WidgetGeometry): WidgetGeometry {
  if (typeof window === "undefined") return g;
  const width = Math.max(310, Math.min(g.width, window.innerWidth - 20));
  const height = Math.max(320, Math.min(g.height, window.innerHeight - 40));
  const maxX = Math.max(8, window.innerWidth - (g.open && !g.minimized ? width : 72) - 8);
  const maxY = Math.max(56, window.innerHeight - (g.open && !g.minimized ? height : 72) - 8);
  return {
    ...g,
    width,
    height,
    x: Math.max(8, Math.min(g.x, maxX)),
    y: Math.max(56, Math.min(g.y, maxY)),
  };
}

/**
 * Phase 13 全站可移动悬浮智能体（正式替代旧局部 CopilotDrawer）：
 * 1. 独立 WEB_COPILOT 会话窗隔离；
 * 2. 收起与平时 0-Token 消耗；
 * 3. 自由拖拽 + 边缘缩放 + 贴边最小化 + 跨路由保持位置与上下文；
 * 4. 熔断/断网自动切 0-Token 本地只读四段故障定位与跳转按钮。
 */
export function FloatingAgentWidget() {
  const location = useLocation();
  const navigate = useNavigate();

  const [geom, setGeom] = useState<WidgetGeometry>(() => {
    try {
      const raw = localStorage.getItem(GEOMETRY_KEY);
      if (raw) return clampGeometry({ ...defaultGeometry(), ...JSON.parse(raw) });
    } catch {
      // ignore storage errors
    }
    return defaultGeometry();
  });

  const [status, setStatus] = useState<FloatingStatusResponse | null>(null);
  const [messages, setMessages] = useState<WidgetMessage[]>([]);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [question, setQuestion] = useState("");
  const [offlineOnly, setOfflineOnly] = useState(false);
  const [busy, setBusy] = useState(false);
  const [contextHint, setContextHint] = useState<{ targetId?: string; label?: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const listEndRef = useRef<HTMLDivElement>(null);
  const dragStateRef = useRef<{
    kind: "move" | "resize";
    startX: number;
    startY: number;
    orig: WidgetGeometry;
  } | null>(null);

  useEffect(() => {
    try {
      localStorage.setItem(GEOMETRY_KEY, JSON.stringify(geom));
    } catch {
      // ignore storage errors
    }
  }, [geom]);

  useEffect(() => {
    const onResize = () => setGeom((prev) => clampGeometry(prev));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  // 仅当展开窗口时按需读取 0-Token 状态与 WEB_COPILOT 历史，平时零请求
  const loadWhenExpanded = useCallback(async () => {
    if (historyLoaded) return;
    try {
      const [st, hist] = await Promise.all([
        floatingAgentApi.status(),
        floatingAgentApi.history(SESSION_ID),
      ]);
      setStatus(st);
      if (st.budget_tripped) setOfflineOnly(true);
      if (hist.turns.length > 0) {
        setMessages(
          hist.turns.map((t, idx) => ({
            id: `hist_${idx}`,
            role: t.role === "USER" ? "USER" : "ASSISTANT",
            text: t.content,
          })),
        );
      }
      setHistoryLoaded(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "悬浮智能体状态读取失败，可直接使用离线诊断。");
    }
  }, [historyLoaded]);

  useEffect(() => {
    if (geom.open && !geom.minimized) {
      void loadWhenExpanded();
    }
  }, [geom.open, geom.minimized, loadWhenExpanded]);

  useEffect(() => {
    listEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, geom.open]);

  // 监听来自编辑器 / 实验室等页面的上下文绑定与显式提问事件
  useEffect(() => {
    const onContext = (evt: Event) => {
      const detail = (evt as CustomEvent<{ targetId?: string; label?: string }>).detail;
      setContextHint(detail || null);
    };
    const onAsk = (evt: Event) => {
      const detail = (evt as CustomEvent<{ question?: string; targetId?: string; label?: string }>).detail;
      if (detail?.targetId || detail?.label) {
        setContextHint({ targetId: detail.targetId, label: detail.label });
      }
      if (detail?.question) setQuestion(detail.question);
      setGeom((prev) => clampGeometry({ ...prev, open: true, minimized: false }));
    };
    window.addEventListener("dafeiyu:floating-context", onContext);
    window.addEventListener("dafeiyu:floating-ask", onAsk);
    return () => {
      window.removeEventListener("dafeiyu:floating-context", onContext);
      window.removeEventListener("dafeiyu:floating-ask", onAsk);
    };
  }, []);

  // 拖拽定位与边缘缩放鼠标事件处理
  useEffect(() => {
    const onMouseMove = (e: MouseEvent) => {
      const st = dragStateRef.current;
      if (!st) return;
      const dx = e.clientX - st.startX;
      const dy = e.clientY - st.startY;
      if (st.kind === "move") {
        setGeom(
          clampGeometry({
            ...st.orig,
            x: st.orig.x + dx,
            y: st.orig.y + dy,
          }),
        );
      } else {
        setGeom(
          clampGeometry({
            ...st.orig,
            width: st.orig.width + dx,
            height: st.orig.height + dy,
          }),
        );
      }
    };
    const onMouseUp = () => {
      dragStateRef.current = null;
    };
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("mouseup", onMouseUp);
    return () => {
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("mouseup", onMouseUp);
    };
  }, []);

  const handleZeroTokenDiagnose = async () => {
    setBusy(true);
    setError(null);
    try {
      const report = await floatingAgentApi.diagnose({
        query: question.trim() || "全链路检查",
        target_id: contextHint?.targetId,
        current_route: location.pathname,
      });
      setMessages((prev) => [
        ...prev,
        {
          id: `diag_${Date.now()}`,
          role: "ASSISTANT",
          text: report.markdown_zh,
          zeroTokenOffline: true,
          fixActions: report.fix_actions,
          faultReport: report,
        },
      ]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "0-Token 故障诊断执行失败");
    } finally {
      setBusy(false);
    }
  };

  const handleZeroTokenGovernance = async () => {
    setBusy(true);
    setError(null);
    try {
      const audit = await floatingAgentApi.governance(7);
      setMessages((prev) => [
        ...prev,
        {
          id: `gov_${Date.now()}`,
          role: "ASSISTANT",
          text: audit.summary_zh,
          zeroTokenOffline: true,
          governance: audit,
        },
      ]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "数据治理只读盘点失败");
    } finally {
      setBusy(false);
    }
  };

  const handleSendChat = async (e?: FormEvent) => {
    if (e) e.preventDefault();
    const q = question.trim();
    if (!q || busy) return;
    setBusy(true);
    setError(null);
    const userMsg: WidgetMessage = { id: `u_${Date.now()}`, role: "USER", text: q };
    setMessages((prev) => [...prev, userMsg]);
    setQuestion("");
    try {
      const res: FloatingChatResponse = await floatingAgentApi.chat({
        question: q,
        session_id: SESSION_ID,
        current_route: location.pathname,
        page_context: contextHint ? { context_label: contextHint.label || "" } : {},
        target_id: contextHint?.targetId || null,
        offline_only: offlineOnly,
        explicit_trigger: true,
      });
      setMessages((prev) => [
        ...prev,
        {
          id: `a_${Date.now()}`,
          role: "ASSISTANT",
          text: res.answer,
          degraded: res.degraded,
          zeroTokenOffline: res.zero_token_offline,
          fixActions: res.fix_actions,
          faultReport: res.fault_report,
        },
      ]);
      const st = await floatingAgentApi.status().catch(() => null);
      if (st) setStatus(st);
    } catch (err) {
      setError(err instanceof Error ? err.message : "对话发送失败，请尝试切换离线 0-Token 诊断");
    } finally {
      setBusy(false);
    }
  };

  const handleClear = async () => {
    try {
      await floatingAgentApi.clearHistory(SESSION_ID);
      setMessages([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "清空历史失败");
    }
  };

  // 收起或贴边小圆球态（严守闲置 0-Token）
  if (!geom.open || geom.minimized) {
    return (
      <div className="fixed bottom-5 right-5 z-40 flex items-center gap-2">
        <button
          type="button"
          onClick={() => setGeom((prev) => clampGeometry({ ...prev, open: true, minimized: false }))}
          title="展开大肥鱼悬浮智能体（闲置态严格 0-Token）"
          aria-label="打开全站悬浮智能体"
          className="group flex items-center gap-2 rounded-full border border-violet-300 bg-gradient-to-r from-violet-600 to-fuchsia-600 px-3.5 py-2.5 text-xs font-semibold text-white shadow-lg transition hover:scale-105"
        >
          <Bot className="h-4 w-4" />
          <span>大肥鱼助手</span>
          <span className="rounded-full bg-white/20 px-1.5 py-0.5 text-[10px]">0T 待命</span>
        </button>
      </div>
    );
  }

  return (
    <section
      aria-label="大肥鱼全站悬浮智能体"
      style={{
        left: `${geom.x}px`,
        top: `${geom.y}px`,
        width: `${geom.width}px`,
        height: `${geom.height}px`,
      }}
      className="dfy-surface fixed z-40 flex flex-col overflow-hidden rounded-xl border border-violet-300 bg-white shadow-2xl"
    >
      {/* 可拖拽顶部标题栏 */}
      <div
        onMouseDown={(e) => {
          if ((e.target as HTMLElement).closest("button")) return;
          dragStateRef.current = {
            kind: "move",
            startX: e.clientX,
            startY: e.clientY,
            orig: geom,
          };
        }}
        className="flex cursor-move select-none items-center justify-between border-b border-slate-200 bg-gradient-to-r from-violet-600 to-indigo-700 px-3 py-2 text-white"
      >
        <div className="flex min-w-0 items-center gap-2">
          <GripHorizontal className="h-4 w-4 shrink-0 opacity-80" />
          <Bot className="h-4 w-4 shrink-0" />
          <div className="min-w-0">
            <div className="truncate text-xs font-semibold">全站悬浮智能体（只读护栏）</div>
            <div className="truncate text-[10px] opacity-85">
              WEB_COPILOT 隔离 · 当前页: {location.pathname}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={handleClear}
            title="清空 WEB_COPILOT 历史"
            aria-label="清空悬浮智能体历史"
            className="rounded p-1 hover:bg-white/15"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setGeom((prev) => ({ ...prev, minimized: true }))}
            title="贴边最小化（0-Token 休眠）"
            aria-label="最小化悬浮智能体"
            className="rounded p-1 hover:bg-white/15"
          >
            <Minus className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setGeom((prev) => ({ ...prev, open: false }))}
            title="关闭小窗"
            aria-label="关闭悬浮智能体"
            className="rounded p-1 hover:bg-white/15"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* 状态指示与快捷 0-Token 工具条 */}
      <div className="dfy-surface-subtle space-y-2 border-b border-slate-200 bg-slate-50 px-3 py-2 text-[11px]">
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="inline-flex items-center gap-1 rounded bg-emerald-100 px-1.5 py-0.5 font-medium text-emerald-800">
              <ShieldCheck className="h-3 w-3" />
              只读防越权
            </span>
            {status?.budget_tripped && (
              <span className="inline-flex items-center gap-1 rounded bg-amber-100 px-1.5 py-0.5 font-medium text-amber-800">
                <WifiOff className="h-3 w-3" />
                已熔断·自动0T兜底
              </span>
            )}
          </div>
          <label className="inline-flex cursor-pointer items-center gap-1 text-slate-600">
            <input
              type="checkbox"
              checked={offlineOnly}
              onChange={(e) => setOfflineOnly(e.target.checked)}
              className="rounded border-slate-300"
            />
            <span>仅0-Token离线诊断</span>
          </label>
        </div>

        <div className="flex flex-wrap gap-1.5">
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleZeroTokenDiagnose()}
            className="inline-flex items-center gap-1 rounded border border-violet-300 bg-white px-2 py-1 font-medium text-violet-800 hover:bg-violet-50 disabled:opacity-50"
          >
            <Activity className="h-3 w-3" />
            <span>0T 故障寻踪</span>
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleZeroTokenGovernance()}
            className="inline-flex items-center gap-1 rounded border border-teal-300 bg-white px-2 py-1 font-medium text-teal-800 hover:bg-teal-50 disabled:opacity-50"
          >
            <ClipboardList className="h-3 w-3" />
            <span>0T 治理盘点</span>
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setQuestion("当前页面各按钮怎么使用？");
            }}
            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 font-medium text-slate-700 hover:bg-slate-100"
          >
            <Compass className="h-3 w-3" />
            <span>页内操作向导</span>
          </button>
        </div>

        {contextHint?.label && (
          <div className="flex items-center justify-between rounded bg-violet-50 px-2 py-1 text-violet-800">
            <span className="truncate">当前锚定对象：{contextHint.label}</span>
            <button
              type="button"
              onClick={() => setContextHint(null)}
              className="ml-2 shrink-0 underline"
            >
              解绑
            </button>
          </div>
        )}
      </div>

      {/* 对话消息流 */}
      <div className="flex-1 space-y-2.5 overflow-y-auto p-3 text-xs">
        {messages.length === 0 && (
          <div className="dfy-surface-subtle rounded-lg border border-dashed border-slate-300 bg-slate-50 p-3 text-slate-600">
            <div className="flex items-center gap-1.5 font-semibold text-slate-800">
              <Sparkles className="h-3.5 w-3.5 text-violet-600" />
              随时为您排障、治理盘点或白盒导学
            </div>
            <p className="mt-1 leading-relaxed">
              点击上方 <strong>0T 故障寻踪</strong> 或 <strong>0T 治理盘点</strong> 不耗费任何 Token；
              提问时若遇预算熔断或断网，也将自动切回 0-Token 四段式诊断定位。
            </p>
          </div>
        )}

        {messages.map((m) => (
          <div
            key={m.id}
            className={`rounded-lg p-2.5 ${
              m.role === "USER"
                ? "ml-6 bg-violet-600 text-white"
                : "dfy-surface-subtle mr-4 border border-slate-200 bg-slate-50 text-slate-800"
            }`}
          >
            {m.role === "ASSISTANT" && (m.zeroTokenOffline || m.degraded) && (
              <div className="mb-1 inline-flex items-center gap-1 rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-800">
                <CheckCircle2 className="h-3 w-3" />
                {m.degraded ? "熔断/离线 0-Token 自愈诊断" : "0-Token 只读结果"}
              </div>
            )}

            <div className="dfy-wrap-safe whitespace-pre-wrap leading-relaxed">{m.text}</div>

            {m.governance && (
              <div className="mt-2 space-y-1 border-t border-slate-200 pt-2">
                {m.governance.items.map((it) => (
                  <div key={it.key} className="flex items-center justify-between gap-2 text-[11px]">
                    <span className="truncate">{it.title}</span>
                    <button
                      type="button"
                      onClick={() => navigate(it.route)}
                      className={`shrink-0 rounded px-1.5 py-0.5 font-mono font-semibold ${
                        it.count > 0
                          ? "bg-amber-100 text-amber-800 hover:bg-amber-200"
                          : "bg-slate-200 text-slate-600"
                      }`}
                    >
                      {it.count} 项 · 前往
                    </button>
                  </div>
                ))}
              </div>
            )}

            {m.fixActions && m.fixActions.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5 border-t border-slate-200 pt-2">
                {m.fixActions.map((act) => (
                  <button
                    key={`${act.route}_${act.label}`}
                    type="button"
                    onClick={() => navigate(act.route)}
                    className="rounded border border-violet-300 bg-white px-2 py-1 text-[11px] font-medium text-violet-800 hover:bg-violet-50"
                  >
                    {act.label} →
                  </button>
                ))}
              </div>
            )}
          </div>
        ))}
        <div ref={listEndRef} />
      </div>

      {error && (
        <div className="border-t border-red-200 bg-red-50 px-3 py-1.5 text-[11px] text-red-700">
          {error}
        </div>
      )}

      {/* 输入与右下角缩放手柄 */}
      <form
        onSubmit={handleSendChat}
        className="relative flex items-center gap-2 border-t border-slate-200 p-2.5"
      >
        <input
          type="text"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="输入故障/页面操作/白盒原理问题..."
          className="min-w-0 flex-1 rounded-md border border-slate-300 px-2.5 py-1.5 text-xs focus:border-violet-500 focus:outline-none"
        />
        <button
          type="submit"
          disabled={busy || !question.trim()}
          className="inline-flex shrink-0 items-center gap-1 rounded-md bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-700 disabled:opacity-50"
        >
          <Send className="h-3.5 w-3.5" />
          <span>{busy ? "处理中" : "发送"}</span>
        </button>

        <button
          type="button"
          aria-label="拖拽调整悬浮智能体尺寸"
          title="拖拽调整小窗宽高"
          onMouseDown={(e) => {
            e.preventDefault();
            dragStateRef.current = {
              kind: "resize",
              startX: e.clientX,
              startY: e.clientY,
              orig: geom,
            };
          }}
          className="cursor-nwse-resize rounded p-1 text-slate-400 hover:text-slate-700"
        >
          {geom.width > 460 ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
        </button>
      </form>
    </section>
  );
}
