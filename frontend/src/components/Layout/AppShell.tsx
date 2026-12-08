import {
  Activity,
  BookOpen,
  Brain,
  ChevronLeft,
  ChevronRight,
  Coins,
  Compass,
  Database,
  Eye,
  FlaskConical,
  GitBranch,
  Inbox,
  LayoutGrid,
  Lock,
  LogOut,
  Map as MapIcon,
  Menu,
  Package,
  Radio,
  Share2,
  Shield,
  Sparkles,
  TrendingUp,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { type FinOpsSummaryResponse, finopsApi } from "../../api/finops";
import { type IngestStatusResponse, ingestApi } from "../../api/ingest";
import { type SystemInfo, systemApi } from "../../api/system";
import { useAuth } from "../../hooks/useAuth";
import { useThemeMode } from "../../hooks/useThemeMode";
import { FloatingAgentWidget } from "../FloatingAgentWidget";
import { QuickGuideModal } from "../QuickGuideModal";

const NAV_GROUPS = [
  {
    title: "核心业务主线",
    items: [
      { to: "/overview", label: "驾驶舱总览", icon: Activity },
      { to: "/ingest", label: "采集与断连补拉", icon: Radio },
      { to: "/inbox", label: "收件流与防爬补录", icon: Inbox },
      { to: "/kb", label: "双轨隔离知识库", icon: Database },
      { to: "/arsenal", label: "GitHub 开源兵器库", icon: Package },
      { to: "/insights", label: "每周商情洞察", icon: TrendingUp },
      { to: "/board", label: "跨资产灵感创作", icon: LayoutGrid },
    ],
  },
  {
    title: "白盒教学与治理",
    items: [
      { to: "/lab", label: "4合1 专业白盒实验室", icon: FlaskConical },
      { to: "/memories", label: "L0/L1 核心记忆", icon: Brain },
      { to: "/advisor", label: "深度架构师看板", icon: Compass },
      { to: "/qzone", label: "QQ 空间运营台", icon: Share2 },
      { to: "/groups", label: "多群挂载与风控", icon: Shield },
      { to: "/finops", label: "FinOps 与护盾灾备", icon: Coins },
    ],
  },
];

const ROADMAP_PHASES = [
  { phase: "Phase 0~9", name: "三物理库、0-Token 采集、FinOps、双轨工作台、飞书与 QQ 空间", status: "done" },
  { phase: "Phase 10", name: "独立控制面板、VPN 强拦截、四步热备还原与账号护盾", status: "done" },
  { phase: "Phase 11", name: "六平台卡片与分级解析、长截图拼合、GitHub 开源 MD 零遗漏", status: "done" },
  { phase: "Phase 12", name: "Reranker 精排、实体关联图谱、白盒实验室与悬浮智能体后端", status: "done" },
  { phase: "Phase 13", name: "双模式视觉重构、4合1 白盒实验室 UI、兵器库页与悬浮智能体", status: "done" },
  { phase: "Phase 14", name: "多群物理隔离、群文件三态对账、公众群六防线与三阶硬风控", status: "done" },
  { phase: "Phase 15", name: "每周三层商情洞察、6 维商业盈利库、老板汇报与按需 QQ 空间", status: "done" },
  { phase: "Phase 16", name: "私聊精细性格、定时主动私聊、双路线 ASR 与 V2 全量终审", status: "active" },
];

export function AppShell() {
  const { logout } = useAuth();
  const { uiMode, setUiMode, eyeCare, toggleEyeCare } = useThemeMode();
  const location = useLocation();
  const navigate = useNavigate();

  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [roadmapOpen, setRoadmapOpen] = useState(false);
  const [guideOpen, setGuideOpen] = useState(false);
  const [finops, setFinops] = useState<FinOpsSummaryResponse | null>(null);
  const [ingestStatus, setIngestStatus] = useState<IngestStatusResponse | null>(null);
  const [sysInfo, setSysInfo] = useState<SystemInfo | null>(null);

  useEffect(() => {
    let active = true;
    const loadShellStatus = async () => {
      const [fRes, iRes, sRes] = await Promise.allSettled([
        finopsApi.summary(7),
        ingestApi.status(),
        systemApi.info(),
      ]);
      if (!active) return;
      if (fRes.status === "fulfilled") setFinops(fRes.value);
      if (iRes.status === "fulfilled") setIngestStatus(iRes.value);
      if (sRes.status === "fulfilled") setSysInfo(sRes.value);
    };
    void loadShellStatus();
    const onRefresh = () => {
      void loadShellStatus();
    };
    window.addEventListener("dafeiyu:system-refresh", onRefresh);
    const timer = window.setInterval(loadShellStatus, 30000);
    return () => {
      active = false;
      window.removeEventListener("dafeiyu:system-refresh", onRefresh);
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (!roadmapOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setRoadmapOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [roadmapOpen]);

  const budget = finops?.today_budget;
  const spentCny = budget?.spent_amount_cny ?? 0;
  const totalCny = budget?.total_amount_limit_cny ?? 1;
  const budgetPct = totalCny > 0 ? Math.min(100, (spentCny / totalCny) * 100) : 0;
  const isTripped = Boolean(budget?.is_tripped);
  const onebotOnline = Boolean(ingestStatus?.onebot?.connected);
  const quietNursing = Boolean(sysInfo?.account_shield?.quiet_nursing_mode);

  const handleModeSwitch = (targetMode: "cockpit" | "lab") => {
    setUiMode(targetMode);
    if (targetMode === "lab" && location.pathname !== "/lab") {
      navigate("/lab");
    } else if (targetMode === "cockpit" && location.pathname === "/lab") {
      navigate("/overview");
    }
  };

  const sidebarContent = (
    <div className="dfy-surface-subtle flex h-full flex-col justify-between bg-slate-100/90 text-slate-800">
      <div>
        <div className="flex h-[54px] items-center justify-between border-b border-slate-200 px-3">
          {!collapsed && (
            <div className="min-w-0">
              <div className="truncate text-sm font-bold text-slate-900">大肥鱼 V2 工作台</div>
              <div className="truncate text-[11px] text-slate-500">
                {uiMode === "lab" ? "深空紫白盒实验室" : "粉紫白日常驾驶舱"}
              </div>
            </div>
          )}
          <button
            type="button"
            onClick={() => setCollapsed((v) => !v)}
            aria-label={collapsed ? "展开导航栏" : "收起导航栏"}
            className="hidden rounded-md p-1.5 text-slate-500 hover:bg-slate-200/70 hover:text-slate-900 lg:inline-flex"
          >
            {collapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
          </button>
        </div>

        <nav className="space-y-4 p-2.5" aria-label="主导航">
          {NAV_GROUPS.map((group) => (
            <div key={group.title}>
              {!collapsed && (
                <div className="mb-1 px-2 text-[11px] font-semibold tracking-wide text-slate-500">
                  {group.title}
                </div>
              )}
              <div className="space-y-0.5">
                {group.items.map((item) => {
                  const Icon = item.icon;
                  return (
                    <NavLink
                      key={item.to}
                      to={item.to}
                      onClick={() => setMobileOpen(false)}
                      title={collapsed ? item.label : undefined}
                      className={({ isActive }) =>
                        `flex items-center gap-2.5 rounded-md px-2.5 py-2 text-[13px] font-medium transition-colors ${
                          isActive
                            ? "bg-white text-violet-700 shadow-xs ring-1 ring-violet-200"
                            : "text-slate-700 hover:bg-slate-200/60 hover:text-slate-900"
                        }`
                      }
                    >
                      <Icon className="h-4 w-4 shrink-0" />
                      {!collapsed && <span className="truncate">{item.label}</span>}
                    </NavLink>
                  );
                })}
              </div>
            </div>
          ))}
        </nav>
      </div>

      <div className="space-y-1.5 border-t border-slate-200 p-2.5">
        <button
          type="button"
          onClick={() => setRoadmapOpen(true)}
          className="dfy-surface flex w-full items-center gap-2 rounded-md border border-slate-200 bg-white px-2.5 py-2 text-left text-xs text-slate-600 hover:border-violet-300 hover:text-slate-900"
        >
          <MapIcon className="h-4 w-4 shrink-0 text-violet-500" />
          {!collapsed && (
            <div className="min-w-0">
              <div className="font-medium text-slate-800">演进路线只读卡</div>
              <div className="truncate text-[11px] text-slate-500">V2.0 · Phase 16 终审收官</div>
            </div>
          )}
        </button>

        <button
          type="button"
          onClick={logout}
          className="flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-200/60 hover:text-slate-900"
        >
          <LogOut className="h-4 w-4 shrink-0" />
          {!collapsed && <span>退出管理员登录</span>}
        </button>
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen text-slate-900">
      <aside
        className={`hidden shrink-0 border-r border-slate-200 transition-all lg:block ${
          collapsed ? "w-16" : "w-60"
        }`}
      >
        <div className="sticky top-0 h-screen">{sidebarContent}</div>
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="w-60 border-r border-slate-200 bg-slate-100">{sidebarContent}</div>
          <div
            className="flex-1 bg-slate-900/30"
            onClick={() => setMobileOpen(false)}
            aria-hidden="true"
          />
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="dfy-surface sticky top-0 z-30 flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-4 py-2 lg:px-6">
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              aria-label="打开导航菜单"
              className="rounded-md p-1.5 text-slate-600 hover:bg-slate-100 lg:hidden"
            >
              <Menu className="h-5 w-5" />
            </button>

            {/* V2 双模式一键切换开关 */}
            <div
              role="group"
              aria-label="界面工作模式切换"
              className="dfy-surface-subtle inline-flex items-center rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs"
            >
              <button
                type="button"
                onClick={() => handleModeSwitch("cockpit")}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 font-medium transition ${
                  uiMode === "cockpit"
                    ? "bg-white text-fuchsia-700 shadow-xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span>日常驾驶舱</span>
              </button>
              <button
                type="button"
                onClick={() => handleModeSwitch("lab")}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 font-medium transition ${
                  uiMode === "lab"
                    ? "bg-violet-600 text-white shadow-xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <FlaskConical className="h-3.5 w-3.5" />
                <span>专业白盒实验室</span>
              </button>
            </div>

            <NavLink
              to="/overview#phase-console"
              title={`点击前往配置时期与继承；当前继承：${(sysInfo?.runtime_context?.inherited_phases || []).join(", ") || "无"}`}
              className="inline-flex items-center gap-1 rounded-full border border-violet-200 bg-violet-50 px-2.5 py-0.5 text-[11px] font-medium text-violet-800 hover:bg-violet-100"
            >
              <GitBranch className="h-3 w-3" />
              <span>时期: {sysInfo?.runtime_context?.active_phase || "INCUBATION"}</span>
            </NavLink>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={toggleEyeCare}
              title="切换柔和护眼与减弱微流光动效"
              className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-medium ${
                eyeCare
                  ? "border-emerald-300 bg-emerald-50 text-emerald-800"
                  : "border-slate-200 bg-slate-50 text-slate-600 hover:text-slate-900"
              }`}
            >
              <Eye className="h-3.5 w-3.5" />
              <span>{eyeCare ? "护眼模式" : "标准动效"}</span>
            </button>

            <button
              type="button"
              onClick={() => setGuideOpen(true)}
              className="inline-flex items-center gap-1 rounded-full border border-fuchsia-200 bg-fuchsia-50 px-2.5 py-1 text-xs font-medium text-fuchsia-800 hover:bg-fuchsia-100"
            >
              <BookOpen className="h-3.5 w-3.5" />
              <span>脱离AI速查卡</span>
            </button>

            <NavLink
              to="/overview"
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${
                quietNursing
                  ? "border-violet-300 bg-violet-100 text-violet-900"
                  : onebotOnline
                    ? "border-green-200 bg-green-50 text-green-700"
                    : "border-amber-200 bg-amber-50 text-amber-800"
              }`}
            >
              <span
                className={`h-2 w-2 rounded-full ${
                  quietNursing ? "bg-violet-600" : onebotOnline ? "bg-green-600" : "bg-amber-500"
                }`}
              />
              <span>
                {quietNursing ? "静默养号中" : onebotOnline ? "OneBot 在线" : "OneBot 待连(Web可用)"}
              </span>
            </NavLink>

            <NavLink
              to="/finops"
              className={`inline-flex items-center gap-2 rounded-full border px-2.5 py-1 text-xs font-medium tabular-nums ${
                isTripped
                  ? "border-red-300 bg-red-600 text-white"
                  : budgetPct >= 70
                    ? "border-amber-200 bg-amber-50 text-amber-800"
                    : "border-slate-200 bg-slate-50 text-slate-700"
              }`}
            >
              <span>
                {isTripped ? "已熔断" : "预算"} ¥{spentCny.toFixed(2)} / ¥{totalCny.toFixed(2)}
              </span>
            </NavLink>
          </div>
        </header>

        <main className="mx-auto w-full max-w-[1600px] flex-1 p-4 lg:p-6">
          <Outlet />
        </main>
      </div>

      {/* 全站悬浮智能体小窗（正式替代旧 CopilotDrawer） */}
      <FloatingAgentWidget />

      {/* 脱离 AI 0-Token 自助速查卡 */}
      <QuickGuideModal open={guideOpen} onClose={() => setGuideOpen(false)} />

      {roadmapOpen && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-slate-900/35"
          role="dialog"
          aria-modal="true"
          aria-label="系统演进路线与只读预留槽位"
        >
          <div className="dfy-surface flex h-full w-full max-w-md flex-col border-l border-slate-200 bg-white shadow-xl">
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
              <div>
                <h3 className="text-[15px] font-semibold text-slate-900">
                  V2.0 系统演进路线（只读状态板）
                </h3>
                <p className="text-xs text-slate-500">
                  严格遵守阶段边界：未实现阶段不放置假开关或空按钮
                </p>
              </div>
              <button
                type="button"
                aria-label="关闭演进路线抽屉"
                onClick={() => setRoadmapOpen(false)}
                className="rounded p-1 text-slate-500 hover:bg-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="flex-1 space-y-3 overflow-y-auto p-5">
              {ROADMAP_PHASES.map((item) => (
                <div
                  key={item.phase}
                  className={`rounded-lg border p-3 ${
                    item.status === "active"
                      ? "border-violet-300 bg-violet-50/70"
                      : item.status === "done"
                        ? "border-green-200 bg-green-50/50"
                        : "border-slate-200 bg-slate-50"
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-xs font-semibold text-slate-800">
                      {item.phase}
                    </span>
                    <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-600">
                      {item.status === "planned" && <Lock className="h-3 w-3" />}
                      {item.status === "done"
                        ? "已验收"
                        : item.status === "active"
                          ? "当前建设中"
                          : "后续规划态"}
                    </span>
                  </div>
                  <div className="mt-1 text-xs text-slate-600">{item.name}</div>
                </div>
              ))}

              <div className="dfy-surface-subtle rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
                <div className="font-semibold text-slate-800">底层预留与激活槽位（只读）</div>
                <pre className="dfy-code-block mt-2 overflow-x-auto p-2.5 text-[11px]">
                  {JSON.stringify(sysInfo?.v2_v3_reserved_slots || {}, null, 2)}
                </pre>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
