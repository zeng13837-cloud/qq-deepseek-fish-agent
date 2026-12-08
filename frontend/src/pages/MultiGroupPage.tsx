import {
  AlertTriangle,
  CheckCircle2,
  FileCheck2,
  FolderSync,
  Lock,
  Plus,
  RefreshCw,
  Shield,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  VolumeX,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import {
  type GroupFileReconciliationView,
  type GroupMountItem,
  type GroupType,
  type InboxIngestMode,
  type ModerationMode,
  type ModerationOverviewResponse,
  multiGroupApi,
  type MultiGroupProfile,
  type RiskLevel,
  type RuleType,
} from "../api/multiGroup";
import { ScopeBadge } from "../components/ScopeBadge";

const GROUP_TYPE_LABELS: Record<GroupType, { label: string; desc: string; badgeClass: string }> = {
  INCUBATION: {
    label: "项目孵化群",
    desc: "群友 @ 创意讨论、历史溯源与轻量聊天；全量进待审箱",
    badgeClass: "bg-violet-100 text-violet-900 border-violet-200",
  },
  FILE_MANAGER: {
    label: "文件管理群",
    desc: "QQ 群文件三态对账、.pptx 多格式检索、非主人不自动下载",
    badgeClass: "bg-sky-100 text-sky-900 border-sky-200",
  },
  PUBLIC_OPERATION: {
    label: "百人公众运营群",
    desc: "六道纵深防线、双向敏感词静默丢弃、单群硬墙防连坐、只落原始湖",
    badgeClass: "bg-rose-100 text-rose-900 border-rose-200",
  },
};

const MOD_MODE_LABELS: Record<ModerationMode, { label: string; desc: string }> = {
  DISABLED: { label: "一阶：关闭 (DISABLED)", desc: "兼容 V1，仅记录不检测也不执法" },
  SHADOW_AUDIT: { label: "二阶：影子审计 (SHADOW_AUDIT)", desc: "0-Token 检测并私聊告警主人，对群零处罚" },
  SEMI_AUTO_CONFIRM: { label: "三阶：半自动审批 (#Mxx)", desc: "生成 5 分钟 #Mxx 工单，主人确认后执行（禁自动踢人）" },
};

function formatSize(bytes: number): string {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function MultiGroupPage() {
  const [groups, setGroups] = useState<MultiGroupProfile[]>([]);
  const [mounts, setMounts] = useState<GroupMountItem[]>([]);
  const [globalMute, setGlobalMute] = useState(false);
  const [quietNursing, setQuietNursing] = useState(false);
  const [selectedGid, setSelectedGid] = useState<string>("");
  const [activeTab, setActiveTab] = useState<"runtime" | "mounts" | "files" | "moderation">("runtime");

  // 表单：接入新群 / 编辑群策略
  const [newGid, setNewGid] = useState("");
  const [newName, setNewName] = useState("");
  const [newType, setNewType] = useState<GroupType>("PUBLIC_OPERATION");

  // 编辑当前选中群策略
  const [editName, setEditName] = useState("");
  const [editType, setEditType] = useState<GroupType>("INCUBATION");
  const [editIngestMode, setEditIngestMode] = useState<InboxIngestMode>("ALL_MESSAGES");
  const [editAmtCap, setEditAmtCap] = useState<string>("");
  const [editTokCap, setEditTokCap] = useState<string>("");
  const [editCooldown, setEditCooldown] = useState<number>(30);
  const [editMaxChars, setEditMaxChars] = useState<number>(0);
  const [editDelayMin, setEditDelayMin] = useState<number>(0);
  const [editDelayMax, setEditDelayMax] = useState<number>(0);
  const [editSensitiveText, setEditSensitiveText] = useState("");

  // 跨群挂载
  const [mountTargetGid, setMountTargetGid] = useState("");
  const [mountPhase, setMountPhase] = useState("*");

  // 文件群三态对账
  const [fileView, setFileView] = useState<GroupFileReconciliationView | null>(null);

  // 三阶硬风控
  const [modView, setModView] = useState<ModerationOverviewResponse | null>(null);
  const [ruleType, setRuleType] = useState<RuleType>("BANNED_WORD");
  const [ruleRisk, setRuleRisk] = useState<RiskLevel>("MEDIUM");
  const [ruleParam, setRuleParam] = useState("");

  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const selectedGroup = groups.find((g) => g.qq_group_id === selectedGid) || groups[0] || null;

  const loadBase = useCallback(async () => {
    setError(null);
    try {
      const [gRes, mRes] = await Promise.all([
        multiGroupApi.listGroups(),
        multiGroupApi.listMounts(),
      ]);
      setGroups(gRes.groups);
      setMounts(mRes.items);
      setGlobalMute(gRes.emergency_global_mute);
      setQuietNursing(gRes.quiet_nursing_mode);
      setSelectedGid((prev) => {
        if (prev && gRes.groups.some((g) => g.qq_group_id === prev)) return prev;
        return gRes.groups[0]?.qq_group_id || "";
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载多群与风控配置失败");
    }
  }, []);

  const loadGroupDetails = useCallback(async (gid: string) => {
    if (!gid) return;
    try {
      const [fRes, modRes] = await Promise.all([
        multiGroupApi.getFileReconciliation(gid),
        multiGroupApi.getModerationOverview(gid),
      ]);
      setFileView(fRes);
      setModView(modRes);
    } catch {
      // ignore if group has no qq_group_id yet
    }
  }, []);

  useEffect(() => {
    void loadBase();
  }, [loadBase]);

  useEffect(() => {
    if (!selectedGroup) return;
    setEditName(selectedGroup.group_name);
    setEditType(selectedGroup.runtime.group_type);
    setEditIngestMode(selectedGroup.runtime.inbox_ingest_mode);
    setEditAmtCap(
      selectedGroup.runtime.daily_amount_limit_cny !== null
        ? String(selectedGroup.runtime.daily_amount_limit_cny)
        : "",
    );
    setEditTokCap(
      selectedGroup.runtime.daily_token_limit !== null
        ? String(selectedGroup.runtime.daily_token_limit)
        : "",
    );
    setEditCooldown(selectedGroup.at_cooldown_sec);
    setEditMaxChars(selectedGroup.runtime.max_reply_chars);
    setEditDelayMin(selectedGroup.runtime.humanize_delay_ms_min);
    setEditDelayMax(selectedGroup.runtime.humanize_delay_ms_max);
    setEditSensitiveText((selectedGroup.runtime.sensitive_words || []).join("、"));
    if (selectedGroup.qq_group_id) {
      void loadGroupDetails(selectedGroup.qq_group_id);
    }
  }, [selectedGroup, loadGroupDetails]);

  const handleGlobalPanic = async (muted: boolean) => {
    setBusy("global-mute");
    setError(null);
    setToast(null);
    try {
      const res = await multiGroupApi.toggleEmergencyMute("ALL", muted);
      setToast(res.message);
      await loadBase();
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换全群紧急静默总闸失败");
    } finally {
      setBusy(null);
    }
  };

  const handleGroupPanic = async (gid: string, muted: boolean) => {
    setBusy(`mute-${gid}`);
    setError(null);
    setToast(null);
    try {
      const res = await multiGroupApi.toggleEmergencyMute(gid, muted);
      setToast(res.message);
      await loadBase();
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换单群静默失败");
    } finally {
      setBusy(null);
    }
  };

  const handleAddGroup = async () => {
    if (!newGid.trim()) return;
    setBusy("add-group");
    setError(null);
    setToast(null);
    try {
      const res = await multiGroupApi.upsertGroup({
        qq_group_id: newGid.trim(),
        group_name: newName.trim() || undefined,
        group_type: newType,
      });
      setToast(`已接入 QQ 群 ${res.group.qq_group_id}（${GROUP_TYPE_LABELS[newType].label}）`);
      setNewGid("");
      setNewName("");
      setSelectedGid(res.group.qq_group_id);
      await loadBase();
    } catch (err) {
      setError(err instanceof Error ? err.message : "新增 QQ 群失败");
    } finally {
      setBusy(null);
    }
  };

  const handleSaveRuntime = async () => {
    if (!selectedGroup?.qq_group_id) return;
    setBusy("save-runtime");
    setError(null);
    setToast(null);
    try {
      const words = editSensitiveText
        .split(/[、,，\n]/)
        .map((s) => s.trim())
        .filter(Boolean);
      await multiGroupApi.upsertGroup({
        qq_group_id: selectedGroup.qq_group_id,
        group_name: editName.trim() || selectedGroup.group_name,
        group_type: editType,
        at_trigger_mode: selectedGroup.at_trigger_mode,
        at_cooldown_sec: editCooldown,
        runtime_patch: {
          group_type: editType,
          inbox_ingest_mode: editIngestMode,
          daily_amount_limit_cny: editAmtCap.trim() ? Number(editAmtCap) : null,
          daily_token_limit: editTokCap.trim() ? Number(editTokCap) : null,
          max_reply_chars: editMaxChars,
          humanize_delay_ms_min: editDelayMin,
          humanize_delay_ms_max: editDelayMax,
          sensitive_words: words,
        },
      });
      setToast(`已保存群 ${selectedGroup.qq_group_id} 隔离与防线策略`);
      await loadBase();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存群策略失败");
    } finally {
      setBusy(null);
    }
  };

  const handleProbe = async (gid: string) => {
    setBusy(`probe-${gid}`);
    setError(null);
    try {
      const res = await multiGroupApi.probeGroup(gid);
      setToast(`群 ${gid} 能力探针完成：角色=${res.bot_group_role}，${String(res.capabilities.probe_note || "")}`);
      await loadBase();
    } catch (err) {
      setError(err instanceof Error ? err.message : "能力探针调用失败");
    } finally {
      setBusy(null);
    }
  };

  const handleAddMount = async () => {
    if (!selectedGroup?.qq_group_id || !mountTargetGid.trim()) return;
    setBusy("add-mount");
    setError(null);
    try {
      await multiGroupApi.setMount({
        source_group_id: selectedGroup.qq_group_id,
        target_group_id: mountTargetGid.trim(),
        target_phase: mountPhase.trim() || "*",
        visibility_scope: "PUBLIC_GROUP",
        access_mode: "READ_ONLY",
      });
      setToast(`已授权群 ${selectedGroup.qq_group_id} 只读挂载群 ${mountTargetGid.trim()} 公开库`);
      setMountTargetGid("");
      await loadBase();
    } catch (err) {
      setError(err instanceof Error ? err.message : "授权跨群挂载失败");
    } finally {
      setBusy(null);
    }
  };

  const handleDeleteMount = async (mountId: string) => {
    setBusy(`del-mnt-${mountId}`);
    setError(null);
    try {
      await multiGroupApi.deleteMount(mountId);
      setToast("已撤销该跨群挂载授权");
      await loadBase();
    } catch (err) {
      setError(err instanceof Error ? err.message : "取消挂载失败");
    } finally {
      setBusy(null);
    }
  };

  const handleReconcileFiles = async () => {
    if (!selectedGroup?.qq_group_id) return;
    setBusy("reconcile-files");
    setError(null);
    try {
      const res = await multiGroupApi.reconcileFiles(selectedGroup.qq_group_id);
      setToast(
        `0-Token 三态对账完成：扫描 ${String(res.scanned_total ?? 0)} 个文件（新增 ${String(res.added_count ?? 0)} / 新版 ${String(res.updated_count ?? 0)} / 外部删除 ${String(res.externally_deleted_count ?? 0)}）`,
      );
      await loadGroupDetails(selectedGroup.qq_group_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "触发 QQ 群文件三态对账失败");
    } finally {
      setBusy(null);
    }
  };

  const handleConfirmExternalDelete = async (attId: string) => {
    if (!selectedGroup?.qq_group_id) return;
    setBusy(`del-file-${attId}`);
    setError(null);
    try {
      const res = await multiGroupApi.confirmExternalDelete(selectedGroup.qq_group_id, attId);
      setToast(`已确认将 ${res.deprecated_count} 篇失效关联文档转为 DEPRECATED（保留历史溯源）`);
      await loadGroupDetails(selectedGroup.qq_group_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "确认外部删档转 DEPRECATED 失败");
    } finally {
      setBusy(null);
    }
  };

  const handleSwitchModMode = async (mode: ModerationMode) => {
    if (!selectedGroup?.qq_group_id) return;
    setBusy("mod-mode");
    setError(null);
    try {
      await multiGroupApi.setModerationMode(selectedGroup.qq_group_id, mode);
      setToast(`群 ${selectedGroup.qq_group_id} 风控模式已切换为 ${MOD_MODE_LABELS[mode].label}`);
      await Promise.all([loadBase(), loadGroupDetails(selectedGroup.qq_group_id)]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换风控模式失败");
    } finally {
      setBusy(null);
    }
  };

  const handleAddRule = async () => {
    if (!selectedGroup?.qq_group_id) return;
    setBusy("add-rule");
    setError(null);
    try {
      let config: Record<string, unknown> = {};
      if (ruleType === "BANNED_WORD") {
        config = {
          words: ruleParam
            .split(/[、,，\s]+/)
            .map((w) => w.trim())
            .filter(Boolean),
          mod_action: "RECALL_MSG",
        };
      } else if (ruleType === "AD_SPAM") {
        config = {
          patterns: ruleParam.trim() ? [ruleParam.trim()] : [],
          mod_action: "RECALL_MSG",
        };
      } else if (ruleType === "FLOOD") {
        config = { window_sec: 10, max_messages: Number(ruleParam) || 5, mod_action: "MUTE_MEMBER", ban_duration_sec: 600 };
      } else {
        config = { welcome_text: ruleParam.trim() || "欢迎加入交流！请先查看群公告。" };
      }
      await multiGroupApi.createModerationRule({
        group_id: selectedGroup.qq_group_id,
        rule_type: ruleType,
        risk_level: ruleRisk,
        config,
      });
      setRuleParam("");
      setToast("已新增 0-Token 硬风控规则（严禁无人值守自动踢人）");
      await loadGroupDetails(selectedGroup.qq_group_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "新增风控规则失败");
    } finally {
      setBusy(null);
    }
  };

  const handleModTicketAction = async (ticketId: string, action: "confirm" | "cancel") => {
    if (!selectedGroup?.qq_group_id) return;
    setBusy(`mod-t-${ticketId}`);
    setError(null);
    try {
      const res =
        action === "confirm"
          ? await multiGroupApi.confirmModerationTicket(ticketId)
          : await multiGroupApi.cancelModerationTicket(ticketId);
      setToast(res.message);
      await loadGroupDetails(selectedGroup.qq_group_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "处置 #Mxx 风控工单失败");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-6">
      {/* 顶栏标题与 0-Token 全局紧急静默总闸 */}
      <div className="dfy-surface flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white p-5">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-lg font-bold text-slate-900">多群挂载、公众群防线与三阶硬风控</h1>
            <ScopeBadge scope="PUBLIC_GROUP" />
          </div>
          <p className="mt-1 text-xs text-slate-500">
            单 Agent 驱动多群（严格隔离 GLOBAL_OWNER 全局锚点），默认一群一界互不可见；公众群六道防线与三阶风控全程 0-Token。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {quietNursing && (
            <span className="rounded-full border border-violet-300 bg-violet-100 px-3 py-1 text-xs font-medium text-violet-900">
              静默养号观察中（零对外发送）
            </span>
          )}
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void handleGlobalPanic(!globalMute)}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-xs font-semibold transition ${
              globalMute
                ? "bg-emerald-600 text-white hover:bg-emerald-700"
                : "bg-rose-600 text-white hover:bg-rose-700"
            } disabled:opacity-50`}
          >
            <VolumeX className="h-4 w-4" />
            <span>{globalMute ? "解除全群紧急静默总闸" : "0-Token 一键全群紧急静默"}</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700">
          {error}
        </div>
      )}
      {toast && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-800">
          {toast}
        </div>
      )}

      {/* 主体左右布局：左侧群列表与新群接入 + 右侧单群治理 */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <aside className="space-y-4 lg:col-span-4">
          <div className="dfy-surface rounded-xl border border-slate-200 bg-white p-4 space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-bold text-slate-900">已接入 QQ 群档案 ({groups.length})</h2>
              <button
                type="button"
                onClick={() => void loadBase()}
                className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
              >
                <RefreshCw className="h-3 w-3" />
                <span>刷新</span>
              </button>
            </div>

            <div className="space-y-2">
              {groups.map((g) => {
                const isSel = selectedGroup?.profile_id === g.profile_id;
                const tMeta = GROUP_TYPE_LABELS[g.runtime.group_type] || GROUP_TYPE_LABELS.INCUBATION;
                return (
                  <div
                    key={g.profile_id}
                    onClick={() => setSelectedGid(g.qq_group_id)}
                    className={`cursor-pointer rounded-lg border p-3 transition ${
                      isSel
                        ? "border-violet-400 bg-violet-50/70 ring-1 ring-violet-200"
                        : "border-slate-200 bg-white hover:border-violet-200"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="truncate text-xs font-bold text-slate-900">{g.group_name}</div>
                        <div className="font-mono text-[11px] text-slate-500">
                          群号：{g.qq_group_id || "未绑定"} · {g.active_phase}
                        </div>
                      </div>
                      <span className={`shrink-0 rounded border px-2 py-0.5 text-[10px] font-semibold ${tMeta.badgeClass}`}>
                        {tMeta.label}
                      </span>
                    </div>
                    <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-600">
                      <span>
                        今日：¥{g.today_spend.spent_amount_cny.toFixed(3)} / {g.today_spend.spent_tokens}T
                      </span>
                      <span className="font-mono">
                        {g.runtime.emergency_mute ? "🛑 已静默" : `风控:${g.moderation_mode}`}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* 接入新群 */}
          <div className="dfy-surface rounded-xl border border-slate-200 bg-white p-4 space-y-3">
            <div className="flex items-center gap-1.5 text-sm font-bold text-slate-900">
              <Plus className="h-4 w-4 text-violet-600" />
              <span>挂载新 QQ 群</span>
            </div>
            <div className="space-y-2 text-xs">
              <input
                type="text"
                value={newGid}
                onChange={(e) => setNewGid(e.target.value)}
                placeholder="输入 QQ 群号（5~18位纯数字）"
                className="w-full rounded-md border border-slate-300 px-3 py-1.5 font-mono"
              />
              <input
                type="text"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="群备注名称（如 开源资料文件群 / 百人运营群）"
                className="w-full rounded-md border border-slate-300 px-3 py-1.5"
              />
              <select
                value={newType}
                onChange={(e) => setNewType(e.target.value as GroupType)}
                className="w-full rounded-md border border-slate-300 px-3 py-1.5"
              >
                <option value="INCUBATION">项目孵化群（@创意+历史+全量入箱）</option>
                <option value="FILE_MANAGER">文件管理群（群文件三态对账+仅文件入箱）</option>
                <option value="PUBLIC_OPERATION">百人公众运营群（六道防线+仅雷达入箱）</option>
              </select>
              <button
                type="button"
                disabled={busy !== null || !newGid.trim()}
                onClick={() => void handleAddGroup()}
                className="w-full rounded-md bg-violet-600 px-3 py-2 font-medium text-white hover:bg-violet-700 disabled:opacity-50"
              >
                注册并激活群隔离档案
              </button>
            </div>
          </div>
        </aside>

        {/* 右侧详情与治理台 */}
        <section className="space-y-4 lg:col-span-8">
          {!selectedGroup ? (
            <div className="dfy-surface rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-xs text-slate-500">
              暂无已绑定群号的 QQ 群，请在左侧填入 QQ 群号进行接入。
            </div>
          ) : (
            <div className="dfy-surface rounded-xl border border-slate-200 bg-white p-5 space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 pb-4">
                <div>
                  <div className="flex items-center gap-2">
                    <h2 className="text-base font-bold text-slate-900">{selectedGroup.group_name}</h2>
                    <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-xs text-slate-700">
                      {selectedGroup.qq_group_id || "未绑定群号"}
                    </span>
                    <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-600">
                      角色：{selectedGroup.bot_group_role}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-slate-500">
                    {GROUP_TYPE_LABELS[selectedGroup.runtime.group_type]?.desc}
                  </p>
                </div>
                {selectedGroup.qq_group_id && (
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void handleProbe(selectedGroup.qq_group_id)}
                      className="rounded-md border border-slate-300 bg-white px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
                    >
                      探测群权限/群文件接口
                    </button>
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() =>
                        void handleGroupPanic(
                          selectedGroup.qq_group_id,
                          !selectedGroup.runtime.emergency_mute,
                        )
                      }
                      className={`rounded-md px-3 py-1.5 font-medium text-white ${
                        selectedGroup.runtime.emergency_mute
                          ? "bg-emerald-600 hover:bg-emerald-700"
                          : "bg-rose-600 hover:bg-rose-700"
                      }`}
                    >
                      {selectedGroup.runtime.emergency_mute ? "解除本群静默" : "紧急静默本群"}
                    </button>
                  </div>
                )}
              </div>

              {/* 4 个子 Tab */}
              <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-2 text-xs">
                {[
                  { id: "runtime", label: "防线与单群硬墙" },
                  { id: "mounts", label: `跨群知识挂载 (${mounts.length})` },
                  { id: "files", label: `群文件三态对账 (${fileView?.counts.externally_deleted || 0} 待审)` },
                  { id: "moderation", label: `三阶硬风控 (${modView?.config.mode || "DISABLED"})` },
                ].map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setActiveTab(t.id as typeof activeTab)}
                    className={`rounded-md px-3 py-1.5 font-medium transition ${
                      activeTab === t.id
                        ? "bg-violet-600 text-white"
                        : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                    }`}
                  >
                    {t.label}
                  </button>
                ))}
              </div>

              {activeTab === "runtime" && (
                <div className="space-y-4 text-xs">
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-700">群名称</span>
                      <input
                        type="text"
                        value={editName}
                        onChange={(e) => setEditName(e.target.value)}
                        className="w-full rounded-md border border-slate-300 px-3 py-1.5"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-700">群类型定位</span>
                      <select
                        value={editType}
                        onChange={(e) => setEditType(e.target.value as GroupType)}
                        className="w-full rounded-md border border-slate-300 px-3 py-1.5"
                      >
                        <option value="INCUBATION">项目孵化群</option>
                        <option value="FILE_MANAGER">文件管理群</option>
                        <option value="PUBLIC_OPERATION">百人公众运营群</option>
                      </select>
                    </label>
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-700">分群差异化入箱策略</span>
                      <select
                        value={editIngestMode}
                        onChange={(e) => setEditIngestMode(e.target.value as InboxIngestMode)}
                        className="w-full rounded-md border border-slate-300 px-3 py-1.5"
                      >
                        <option value="ALL_MESSAGES">全量消息入待审箱（孵化群）</option>
                        <option value="FILES_AND_LINKS_ONLY">仅文件/卡片/链接入待审箱（文件群）</option>
                        <option value="RADAR_OR_MANUAL_ONLY">仅命中关注雷达入箱，其余只落原始湖（公众群防刷爆）</option>
                      </select>
                    </label>
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-700">单人 @ 冷却秒数</span>
                      <input
                        type="number"
                        min={0}
                        max={3600}
                        value={editCooldown}
                        onChange={(e) => setEditCooldown(Number(e.target.value))}
                        className="w-full rounded-md border border-slate-300 px-3 py-1.5 font-mono"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-700">单群日金额硬墙（元，留空不单设）</span>
                      <input
                        type="text"
                        value={editAmtCap}
                        onChange={(e) => setEditAmtCap(e.target.value)}
                        placeholder="如 0.30（触顶仅静默本群，不连累孵化群/私聊）"
                        className="w-full rounded-md border border-slate-300 px-3 py-1.5 font-mono"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-700">单群日 Token 硬墙（留空不单设）</span>
                      <input
                        type="text"
                        value={editTokCap}
                        onChange={(e) => setEditTokCap(e.target.value)}
                        placeholder="如 80000"
                        className="w-full rounded-md border border-slate-300 px-3 py-1.5 font-mono"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-700">回复最大字数克制上限（0 不限制）</span>
                      <input
                        type="number"
                        min={0}
                        max={4000}
                        value={editMaxChars}
                        onChange={(e) => setEditMaxChars(Number(e.target.value))}
                        className="w-full rounded-md border border-slate-300 px-3 py-1.5 font-mono"
                      />
                    </label>
                    <div className="grid grid-cols-2 gap-2">
                      <label className="space-y-1">
                        <span className="font-semibold text-slate-700">拟人最小延迟(ms)</span>
                        <input
                          type="number"
                          min={0}
                          max={10000}
                          value={editDelayMin}
                          onChange={(e) => setEditDelayMin(Number(e.target.value))}
                          className="w-full rounded-md border border-slate-300 px-3 py-1.5 font-mono"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="font-semibold text-slate-700">拟人最大延迟(ms)</span>
                        <input
                          type="number"
                          min={0}
                          max={15000}
                          value={editDelayMax}
                          onChange={(e) => setEditDelayMax(Number(e.target.value))}
                          className="w-full rounded-md border border-slate-300 px-3 py-1.5 font-mono"
                        />
                      </label>
                    </div>
                  </div>

                  <label className="block space-y-1">
                    <span className="font-semibold text-slate-700">
                      0-Token 双向敏感词补充（顿号/逗号分隔；公众群命中默认静默丢弃、零群内回执）
                    </span>
                    <textarea
                      rows={2}
                      value={editSensitiveText}
                      onChange={(e) => setEditSensitiveText(e.target.value)}
                      placeholder="输入本群额外屏蔽词..."
                      className="w-full rounded-md border border-slate-300 px-3 py-2"
                    />
                  </label>

                  <div className="flex items-center justify-between pt-2">
                    <span className="text-slate-500">
                      能力探针：{selectedGroup.runtime.capabilities.probe_note || "尚未探测"}
                    </span>
                    <button
                      type="button"
                      disabled={busy !== null || !selectedGroup.qq_group_id}
                      onClick={() => void handleSaveRuntime()}
                      className="rounded-md bg-violet-600 px-4 py-2 font-medium text-white hover:bg-violet-700 disabled:opacity-50"
                    >
                      保存本群隔离与防线配置
                    </button>
                  </div>
                </div>
              )}

              {activeTab === "mounts" && (
                <div className="space-y-4 text-xs">
                  <div className="flex items-start gap-2 rounded-lg border border-sky-200 bg-sky-50 p-3 text-sky-900">
                    <Lock className="mt-0.5 h-4 w-4 shrink-0" />
                    <div>
                      <div className="font-semibold">一群一界 · 物理级防跨群与防私密泄漏</div>
                      <p className="mt-0.5 text-[11px]">
                        默认情况下各群知识库互不可见；仅授权挂载的跨群<strong>公开库 (PUBLIC_GROUP · READ_ONLY)</strong>可被检索。系统代码与 AST 门禁物理拒绝任何 PRIVATE_OWNER 私密库挂载。
                      </p>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      value={mountTargetGid}
                      onChange={(e) => setMountTargetGid(e.target.value)}
                      placeholder="授权读取的目标 QQ 群号"
                      className="w-48 rounded-md border border-slate-300 px-3 py-1.5 font-mono"
                    />
                    <input
                      type="text"
                      value={mountPhase}
                      onChange={(e) => setMountPhase(e.target.value)}
                      placeholder="时期 (* 表示全时期)"
                      className="w-36 rounded-md border border-slate-300 px-3 py-1.5 font-mono"
                    />
                    <button
                      type="button"
                      disabled={busy !== null || !mountTargetGid.trim() || !selectedGroup.qq_group_id}
                      onClick={() => void handleAddMount()}
                      className="rounded-md bg-violet-600 px-3 py-1.5 font-medium text-white hover:bg-violet-700 disabled:opacity-50"
                    >
                      授权只读公开库挂载
                    </button>
                  </div>

                  <div className="divide-y divide-slate-200 rounded-lg border border-slate-200">
                    {mounts.length === 0 ? (
                      <div className="p-6 text-center text-slate-500">
                        当前无跨群挂载授权（所有群均严格互不可见）。
                      </div>
                    ) : (
                      mounts.map((m) => (
                        <div key={m.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
                          <div className="flex flex-wrap items-center gap-2">
                            <ScopeBadge scope={m.visibility_scope} />
                            <span className="font-mono font-semibold text-slate-900">
                              群 {m.source_group_id || m.profile_id}
                            </span>
                            <span className="text-slate-400">→ 只读挂载 →</span>
                            <span className="font-mono font-semibold text-sky-800">
                              群 {m.target_group_id}（时期：{m.target_phase}）
                            </span>
                          </div>
                          <button
                            type="button"
                            disabled={busy !== null}
                            onClick={() => void handleDeleteMount(m.id)}
                            className="inline-flex items-center gap-1 rounded border border-red-200 px-2 py-1 text-red-700 hover:bg-red-50"
                          >
                            <Trash2 className="h-3 w-3" />
                            <span>撤销</span>
                          </button>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              )}

              {activeTab === "files" && (
                <div className="space-y-4 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="text-slate-600">
                      上次三态对账：{fileView?.last_reconciled_at || "尚未执行"} · 存量同步 {fileView?.counts.synced || 0} 份
                    </div>
                    <button
                      type="button"
                      disabled={busy !== null || !selectedGroup.qq_group_id}
                      onClick={() => void handleReconcileFiles()}
                      className="inline-flex items-center gap-1.5 rounded-md bg-sky-600 px-3 py-1.5 font-medium text-white hover:bg-sky-700 disabled:opacity-50"
                    >
                      <FolderSync className="h-3.5 w-3.5" />
                      <span>0-Token 三态增量对账</span>
                    </button>
                  </div>

                  {/* 第3态：外部删除标黄待转 DEPRECATED */}
                  <div className="space-y-2">
                    <div className="flex items-center gap-1.5 font-semibold text-amber-900">
                      <AlertTriangle className="h-4 w-4 text-amber-600" />
                      <span>QQ 端已外部删除 · 待确认转 DEPRECATED ({fileView?.externally_deleted.length || 0})</span>
                    </div>
                    {!fileView?.externally_deleted.length ? (
                      <div className="rounded-md border border-dashed border-slate-200 p-4 text-slate-500">
                        暂无 QQ 端已被外部删除的死档。
                      </div>
                    ) : (
                      fileView.externally_deleted.map((f) => (
                        <div
                          key={f.att_id}
                          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300 bg-amber-50/70 p-3"
                        >
                          <div>
                            <div className="font-semibold text-amber-950">{f.file_name}</div>
                            <div className="text-[11px] text-amber-800">
                              大小：{formatSize(f.file_size_bytes)} · 关联活跃文档：{f.linked_docs?.length || 0} 篇
                            </div>
                          </div>
                          <button
                            type="button"
                            disabled={busy !== null}
                            onClick={() => void handleConfirmExternalDelete(f.att_id)}
                            className="rounded-md bg-amber-700 px-3 py-1.5 font-medium text-white hover:bg-amber-800 disabled:opacity-50"
                          >
                            一键转 DEPRECATED（退出检索保溯源）
                          </button>
                        </div>
                      ))
                    )}
                  </div>

                  {/* 第1/2态：新增与同名新版 */}
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    <div className="rounded-lg border border-slate-200 p-3 space-y-2">
                      <div className="flex items-center gap-1.5 font-semibold text-slate-900">
                        <FileCheck2 className="h-4 w-4 text-emerald-600" />
                        <span>新增入箱文件 ({fileView?.added.length || 0})</span>
                      </div>
                      {(fileView?.added || []).slice(0, 8).map((f) => (
                        <div key={f.att_id} className="rounded bg-slate-50 p-2 text-[11px]">
                          <div className="truncate font-medium text-slate-800">{f.file_name}</div>
                          <div className="text-slate-500">{f.folder_name || "根目录"} · {formatSize(f.file_size_bytes)}</div>
                        </div>
                      ))}
                      {!fileView?.added.length && <div className="text-slate-400">暂无新增</div>}
                    </div>

                    <div className="rounded-lg border border-slate-200 p-3 space-y-2">
                      <div className="flex items-center gap-1.5 font-semibold text-slate-900">
                        <CheckCircle2 className="h-4 w-4 text-violet-600" />
                        <span>同名新版更新 ({fileView?.updated.length || 0})</span>
                      </div>
                      {(fileView?.updated || []).slice(0, 8).map((f) => (
                        <div key={f.att_id} className="rounded bg-violet-50/60 p-2 text-[11px]">
                          <div className="truncate font-medium text-violet-950">{f.file_name}</div>
                          <div className="text-violet-700">
                            新版 {formatSize(f.file_size_bytes)}（原 {formatSize(f.previous_file_size_bytes || 0)}）
                          </div>
                        </div>
                      ))}
                      {!fileView?.updated.length && <div className="text-slate-400">暂无新版更新</div>}
                    </div>
                  </div>
                </div>
              )}

              {activeTab === "moderation" && (
                <div className="space-y-4 text-xs">
                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                    {(["DISABLED", "SHADOW_AUDIT", "SEMI_AUTO_CONFIRM"] as ModerationMode[]).map((m) => {
                      const active = modView?.config.mode === m;
                      return (
                        <button
                          key={m}
                          type="button"
                          disabled={busy !== null}
                          onClick={() => void handleSwitchModMode(m)}
                          className={`rounded-lg border p-3 text-left transition ${
                            active
                              ? "border-violet-500 bg-violet-50 ring-1 ring-violet-300"
                              : "border-slate-200 bg-white hover:border-violet-300"
                          }`}
                        >
                          <div className="flex items-center gap-1.5 font-bold text-slate-900">
                            {m === "DISABLED" ? (
                              <Shield className="h-3.5 w-3.5 text-slate-500" />
                            ) : m === "SHADOW_AUDIT" ? (
                              <ShieldAlert className="h-3.5 w-3.5 text-amber-600" />
                            ) : (
                              <ShieldCheck className="h-3.5 w-3.5 text-violet-600" />
                            )}
                            <span>{MOD_MODE_LABELS[m].label}</span>
                          </div>
                          <div className="mt-1 text-[11px] text-slate-600">{MOD_MODE_LABELS[m].desc}</div>
                        </button>
                      );
                    })}
                  </div>

                  {/* 新增规则 */}
                  <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <select
                      value={ruleType}
                      onChange={(e) => setRuleType(e.target.value as RuleType)}
                      className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                    >
                      <option value="BANNED_WORD">违禁词拦截 (BANNED_WORD)</option>
                      <option value="AD_SPAM">广告/引流正则 (AD_SPAM)</option>
                      <option value="FLOOD">滑动窗刷屏 (FLOOD)</option>
                      <option value="NEW_MEMBER">入群审批/欢迎 (NEW_MEMBER)</option>
                    </select>
                    <select
                      value={ruleRisk}
                      onChange={(e) => setRuleRisk(e.target.value as RiskLevel)}
                      className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                    >
                      <option value="LOW">LOW</option>
                      <option value="MEDIUM">MEDIUM</option>
                      <option value="HIGH">HIGH</option>
                      <option value="CRITICAL">CRITICAL</option>
                    </select>
                    <input
                      type="text"
                      value={ruleParam}
                      onChange={(e) => setRuleParam(e.target.value)}
                      placeholder={
                        ruleType === "BANNED_WORD"
                          ? "输入违禁词（逗号分隔）"
                          : ruleType === "FLOOD"
                            ? "10秒内触发条数（默认5）"
                            : ruleType === "NEW_MEMBER"
                              ? "新成员欢迎语"
                              : "自定义广告正则（可选）"
                      }
                      className="min-w-[200px] flex-1 rounded border border-slate-300 bg-white px-2.5 py-1.5"
                    />
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void handleAddRule()}
                      className="rounded bg-violet-600 px-3 py-1.5 font-medium text-white hover:bg-violet-700 disabled:opacity-50"
                    >
                      添加 0-Token 规则
                    </button>
                  </div>

                  {/* 规则与 #Mxx 工单 */}
                  <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                    <div className="space-y-2">
                      <div className="font-semibold text-slate-900">当前生效规则 ({modView?.rules.length || 0})</div>
                      {(modView?.rules || []).map((r) => (
                        <div key={r.id} className="flex items-center justify-between rounded border border-slate-200 p-2.5">
                          <div>
                            <div className="font-semibold text-slate-800">
                              {r.rule_type} · {r.risk_level}
                            </div>
                            <div className="font-mono text-[11px] text-slate-500">
                              {JSON.stringify(r.config)}
                            </div>
                          </div>
                          <button
                            type="button"
                            onClick={() => void multiGroupApi.deleteModerationRule(r.id).then(() => loadGroupDetails(selectedGroup.qq_group_id))}
                            className="rounded p-1 text-red-600 hover:bg-red-50"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      ))}
                      {!modView?.rules.length && <div className="text-slate-400">暂无规则</div>}
                    </div>

                    <div className="space-y-2">
                      <div className="font-semibold text-slate-900">#Mxx 5 分钟半自动审批工单 ({modView?.tickets.length || 0})</div>
                      {(modView?.tickets || []).map((t) => (
                        <div key={t.id} className="space-y-1.5 rounded border border-slate-200 p-2.5">
                          <div className="flex items-center justify-between">
                            <span className="rounded bg-slate-900 px-2 py-0.5 font-mono text-white">
                              {t.confirm_code}
                            </span>
                            <span className="font-mono text-[11px] text-slate-600">{t.status}</span>
                          </div>
                          <div className="text-slate-800">
                            {t.mod_action} · {String(t.payload?.reason || "")}
                          </div>
                          {t.status === "PENDING_CONFIRM" && (
                            <div className="flex gap-2">
                              <button
                                type="button"
                                disabled={busy !== null}
                                onClick={() => void handleModTicketAction(t.id, "confirm")}
                                className="rounded bg-violet-600 px-2.5 py-1 text-white hover:bg-violet-700"
                              >
                                确认执行
                              </button>
                              <button
                                type="button"
                                disabled={busy !== null}
                                onClick={() => void handleModTicketAction(t.id, "cancel")}
                                className="rounded border border-slate-300 px-2.5 py-1 text-slate-700 hover:bg-slate-50"
                              >
                                取消
                              </button>
                            </div>
                          )}
                        </div>
                      ))}
                      {!modView?.tickets.length && <div className="text-slate-400">暂无 #Mxx 工单</div>}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
