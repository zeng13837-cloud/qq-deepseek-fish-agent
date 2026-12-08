import {
  AlertTriangle,
  ArchiveRestore,
  ArrowRightLeft,
  Download,
  Edit3,
  GitFork,
  Layers,
  Lock,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Users,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { fetchProtectedBlob } from "../api/client";
import { evolutionApi, type TopicDigestSummary } from "../api/evolution";
import { exportsApi, type FeishuSyncStatusResponse } from "../api/exports";
import { type KBDocSummary, type VisibilityScope, kbApi } from "../api/kb";
import { RelatedKnowledgePanel } from "../components/RelatedKnowledgePanel";
import { TeachingPopover } from "../components/TeachingPopover";
import { TrackBadge } from "../components/TrackBadge";

export function KnowledgeBasePage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [activeTrack, setActiveTrack] = useState<VisibilityScope | "RECYCLE">("PUBLIC_GROUP");
  const [docKindFilter, setDocKindFilter] = useState<string>("");
  const [syncStatusFilter, setSyncStatusFilter] = useState<string>(
    () => searchParams.get("sync_status") || "",
  );
  const [searchQ, setSearchQ] = useState(() => searchParams.get("q") || "");
  const [relationDoc, setRelationDoc] = useState<KBDocSummary | null>(null);
  const [docs, setDocs] = useState<KBDocSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [feishuStatus, setFeishuStatus] = useState<FeishuSyncStatusResponse | null>(null);
  const [digestTopics, setDigestTopics] = useState<TopicDigestSummary[]>([]);
  const [selectedDigestTopic, setSelectedDigestTopic] = useState("");
  const [digestBusy, setDigestBusy] = useState(false);

  // 分层高危弹窗状态
  const [migrateTarget, setMigrateTarget] = useState<KBDocSummary | null>(null);
  const [migrateConfirmed, setMigrateConfirmed] = useState(false);
  const [purgeTarget, setPurgeTarget] = useState<KBDocSummary | null>(null);
  const [purgeConfirmText, setPurgeConfirmText] = useState("");
  const [cascadeChildren, setCascadeChildren] = useState(false);
  const [modalBusy, setModalBusy] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);
  const [retryBusyId, setRetryBusyId] = useState<string | null>(null);

  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const urlSyncStatus = searchParams.get("sync_status") || "";
  const urlQ = searchParams.get("q") || "";
  useEffect(() => {
    setSyncStatusFilter(urlSyncStatus);
  }, [urlSyncStatus]);
  useEffect(() => {
    if (urlQ) setSearchQ(urlQ);
  }, [urlQ]);

  const loadDocs = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const effectiveKind =
        activeTrack === "PUBLIC_GROUP" && docKindFilter === "PRIVATE_NOTE"
          ? ""
          : docKindFilter;
      const [res, digRes, fsRes] = await Promise.all([
        activeTrack === "RECYCLE"
          ? kbApi.list({
              status: "RECYCLE_BIN",
              doc_kind: effectiveKind || undefined,
              include_recycle_bin: true,
              q: searchQ || undefined,
            })
          : kbApi.list({
              visibility_scope: activeTrack,
              doc_kind: effectiveKind || undefined,
              sync_status: syncStatusFilter || undefined,
              q: searchQ || undefined,
            }),
        activeTrack === "RECYCLE"
          ? Promise.resolve({ items: [], count: 0 })
          : evolutionApi.listTopicDigests(activeTrack),
        exportsApi.getFeishuStatus().catch(() => null),
      ]);
      setDocs(res.items);
      setTotal(res.total);
      setFeishuStatus(fsRes);
      setDigestTopics(digRes.items);
      setSelectedDigestTopic((prev) => {
        if (prev && digRes.items.some((item) => item.topic_name === prev)) {
          return prev;
        }
        return digRes.items[0]?.topic_name ?? "";
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载知识库文档失败");
    } finally {
      setLoading(false);
    }
  }, [activeTrack, docKindFilter, syncStatusFilter, searchQ]);

  const handleRebuildTopicDigest = async () => {
    if (activeTrack === "RECYCLE" || !selectedDigestTopic.trim()) return;
    setDigestBusy(true);
    setError(null);
    setBanner(null);
    try {
      const res = await evolutionApi.rebuildTopicDigest({
        topic_name: selectedDigestTopic.trim(),
        visibility_scope: activeTrack,
      });
      setBanner(
        `已在 ${res.visibility_scope} 轨道更新「${res.topic_name}」专题滚动摘要（聚合 ${res.source_doc_count} 篇同轨文档）`,
      );
      await loadDocs();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新专题滚动摘要失败");
    } finally {
      setDigestBusy(false);
    }
  };

  useEffect(() => {
    void loadDocs();
  }, [loadDocs]);

  const handleQuickCreate = async () => {
    const scope: VisibilityScope = activeTrack === "PUBLIC_GROUP" ? "PUBLIC_GROUP" : "PRIVATE_OWNER";
    try {
      const created = await kbApi.create({
        title: `新建${scope === "PUBLIC_GROUP" ? "公开" : "私密"}知识条目`,
        public_content_md: "",
        private_note_md: "",
        visibility_scope: scope,
        doc_kind: scope === "PUBLIC_GROUP" ? "INSIGHT_CARD" : "DOC_ARCHIVE",
        topic_name: "手工新建",
        tags: [],
        maturity_status: "EMERGING",
        source_raw_msg_ids: [],
        source_att_ids: [],
        dynamic_metadata: {},
        sync_external_enabled: true,
        chunk_strategy_id: "default_paragraph",
        chunk_strategy_version: "v1",
      });
      navigate(`/kb/edit/${created.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "新建文档失败");
    }
  };

  const handleMigrateConfirm = async () => {
    if (!migrateTarget) return;
    const toScope: VisibilityScope =
      migrateTarget.visibility_scope === "PRIVATE_OWNER" ? "PUBLIC_GROUP" : "PRIVATE_OWNER";
    if (toScope === "PUBLIC_GROUP" && !migrateConfirmed) return;
    setModalBusy(true);
    setModalError(null);
    setError(null);
    try {
      await kbApi.migrateVisibility(migrateTarget.id, toScope, toScope === "PUBLIC_GROUP");
      setBanner(`已原子迁移「${migrateTarget.title}」至 ${toScope}`);
      setMigrateTarget(null);
      setMigrateConfirmed(false);
      await loadDocs();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : "密级迁移失败");
    } finally {
      setModalBusy(false);
    }
  };

  const handlePurgeConfirm = async () => {
    if (!purgeTarget || purgeConfirmText.trim() !== purgeTarget.title.trim()) return;
    setModalBusy(true);
    setModalError(null);
    setError(null);
    try {
      await kbApi.purge(purgeTarget.id, cascadeChildren);
      setBanner(`已从四端彻底粉碎清除「${purgeTarget.title}」`);
      setPurgeTarget(null);
      setPurgeConfirmText("");
      await loadDocs();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : "彻底粉碎失败");
    } finally {
      setModalBusy(false);
    }
  };

  const handleDownloadMigrationZip = async (scope: VisibilityScope) => {
    setError(null);
    try {
      const { blob } = await fetchProtectedBlob("/api/v1/kb/export/migration-zip", {
        method: "POST",
        body: JSON.stringify({ target_scope: scope, include_raw_evidence: true }),
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `dafeiyu_${scope.toLowerCase()}_migration.zip`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "下载独立拆迁包失败");
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900">双轨物理隔离知识库管理台</h1>
            <TeachingPopover tipKey="dual_track_isolation" />
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            公开问答轨与私密留档轨分库、分目录、分向量存储，支持按密级一键导出零交叉引用拆迁 ZIP 包。
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => handleDownloadMigrationZip("PUBLIC_GROUP")}
            className="inline-flex items-center gap-1 rounded-md border border-teal-300 bg-teal-50 px-3 py-1.5 text-xs font-medium text-teal-800 hover:bg-teal-100"
          >
            <Download className="h-3.5 w-3.5" />
            拆迁导出公开 ZIP
          </button>
          <button
            type="button"
            onClick={() => handleDownloadMigrationZip("PRIVATE_OWNER")}
            className="inline-flex items-center gap-1 rounded-md border border-violet-300 bg-violet-50 px-3 py-1.5 text-xs font-medium text-violet-800 hover:bg-violet-100"
          >
            <Download className="h-3.5 w-3.5" />
            拆迁导出私密 ZIP
          </button>
          <button
            type="button"
            onClick={handleQuickCreate}
            className="inline-flex items-center gap-1 rounded-md bg-blue-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-blue-800"
          >
            <Plus className="h-3.5 w-3.5" />
            新建文档
          </button>
        </div>
      </div>

      {/* 顶部双轨硬切换器 */}
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        <button
          type="button"
          onClick={() => {
            setSelectedDigestTopic("");
            setActiveTrack("PUBLIC_GROUP");
          }}
          className={`flex items-center gap-3 rounded-lg border p-3 text-left transition-colors ${
            activeTrack === "PUBLIC_GROUP"
              ? "border-teal-400 bg-teal-50 text-teal-900"
              : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
          }`}
        >
          <Users className="h-5 w-5 shrink-0 text-teal-700" />
          <div>
            <div className="text-sm font-semibold">公开问答轨 (PUBLIC_GROUP)</div>
            <div className="text-[11px] opacity-80">群内 @大肥鱼 唯一可检索库</div>
          </div>
        </button>

        <button
          type="button"
          onClick={() => {
            setSelectedDigestTopic("");
            setActiveTrack("PRIVATE_OWNER");
          }}
          className={`flex items-center gap-3 rounded-lg border p-3 text-left transition-colors ${
            activeTrack === "PRIVATE_OWNER"
              ? "border-violet-400 bg-violet-50 text-violet-900"
              : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
          }`}
        >
          <Lock className="h-5 w-5 shrink-0 text-violet-700" />
          <div>
            <div className="text-sm font-semibold">私密留档轨 (PRIVATE_OWNER)</div>
            <div className="text-[11px] opacity-80">严格隔离：仅主人私聊与后台可见</div>
          </div>
        </button>

        <button
          type="button"
          onClick={() => {
            setSelectedDigestTopic("");
            setActiveTrack("RECYCLE");
          }}
          className={`flex items-center gap-3 rounded-lg border p-3 text-left transition-colors ${
            activeTrack === "RECYCLE"
              ? "border-red-300 bg-red-50 text-red-900"
              : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
          }`}
        >
          <Trash2 className="h-5 w-5 shrink-0 text-slate-600" />
          <div>
            <div className="text-sm font-semibold">30 天回收站</div>
            <div className="text-[11px] opacity-80">已软删退出检索，可恢复或彻底粉碎</div>
          </div>
        </button>
      </div>

      {banner && (
        <div className="rounded-md border border-green-200 bg-green-50 px-4 py-2 text-xs text-green-800">
          {banner}
        </div>
      )}
      {error && (
        <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-xs text-red-700">
          {error}
        </div>
      )}

      {/* 按轨道物理隔离的专题滚动摘要合成器（回收站视图隐藏） */}
      {activeTrack !== "RECYCLE" && (
        <div
          className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-2.5 text-xs ${
            activeTrack === "PUBLIC_GROUP"
              ? "border-teal-200 bg-teal-50/50 text-teal-900"
              : "border-violet-200 bg-violet-50/50 text-violet-900"
          }`}
        >
          <div className="flex flex-wrap items-center gap-2">
            <Layers className="h-4 w-4 shrink-0" />
            <span className="font-semibold">
              {activeTrack === "PUBLIC_GROUP" ? "公开轨" : "私密轨"} · 专题滚动摘要合成器
            </span>
            <span className="opacity-80">（严格聚合同轨已发布文档，Macro 宏观提问优先加权命中）</span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="text"
              list={`topics-${activeTrack}`}
              value={selectedDigestTopic}
              onChange={(e) => setSelectedDigestTopic(e.target.value)}
              placeholder="选择或输入专题名..."
              className="w-44 rounded border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-800"
            />
            <datalist id={`topics-${activeTrack}`}>
              {digestTopics.map((dt) => (
                <option key={`${dt.visibility_scope}-${dt.topic_name}`} value={dt.topic_name} />
              ))}
            </datalist>
            <button
              type="button"
              disabled={digestBusy || !selectedDigestTopic.trim()}
              onClick={handleRebuildTopicDigest}
              className="inline-flex items-center gap-1 rounded bg-indigo-700 px-3 py-1 font-medium text-white hover:bg-indigo-800 disabled:cursor-not-allowed disabled:opacity-45"
            >
              <RefreshCw className={`h-3 w-3 ${digestBusy ? "animate-spin" : ""}`} />
              立即刷新本轨专题摘要
            </button>
          </div>
        </div>
      )}

      {/* 列表检索与表格 */}
      <section className="rounded-lg border border-slate-200 bg-white">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2 flex-1">
            <div className="relative flex-1 min-w-[200px] max-w-xs">
              <Search className="absolute left-2.5 top-2 h-4 w-4 text-slate-400" />
              <input
                type="text"
                placeholder="按标题或专题搜索文档..."
                value={searchQ}
                onChange={(e) => setSearchQ(e.target.value)}
                className="w-full rounded-md border border-slate-300 pl-8 pr-3 py-1.5 text-xs"
              />
            </div>
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              {[
                { key: "", label: "全部类型" },
                { key: "INSIGHT_CARD", label: "洞察卡" },
                { key: "TOPIC_DIGEST", label: "专题滚动摘要" },
                { key: "DOC_ARCHIVE", label: "归档文档" },
                ...(activeTrack !== "PUBLIC_GROUP"
                  ? [{ key: "PRIVATE_NOTE", label: "私密批注" }]
                  : []),
              ].map((pill) => (
                <button
                  key={pill.key || "ALL"}
                  type="button"
                  onClick={() => setDocKindFilter(pill.key)}
                  className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 font-medium ${
                    docKindFilter === pill.key
                      ? pill.key === "TOPIC_DIGEST"
                        ? "border-indigo-400 bg-indigo-50 text-indigo-800"
                        : "border-blue-600 bg-blue-50 text-blue-700"
                      : "border-slate-200 text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  {pill.key === "TOPIC_DIGEST" && <Sparkles className="h-3 w-3" />}
                  {pill.label}
                </button>
              ))}
              {activeTrack !== "RECYCLE" &&
                (feishuStatus?.runtime_enabled ||
                  (feishuStatus?.mapping_counts.FAILED ?? 0) > 0 ||
                  syncStatusFilter === "FAILED") && (
                  <button
                    type="button"
                    onClick={() => {
                      const next = syncStatusFilter === "FAILED" ? "" : "FAILED";
                      setSyncStatusFilter(next);
                      if (next) {
                        setSearchParams({ sync_status: next });
                      } else {
                        setSearchParams({});
                      }
                    }}
                    className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 font-medium ${
                      syncStatusFilter === "FAILED"
                        ? "border-red-500 bg-red-50 text-red-700"
                        : "border-red-200 bg-white text-red-700 hover:bg-red-50"
                    }`}
                  >
                    <AlertTriangle className="h-3 w-3" />
                    仅看飞书失败 ({feishuStatus?.mapping_counts.FAILED ?? 0})
                  </button>
                )}
            </div>
          </div>
          <span className="font-mono text-xs tabular-nums text-slate-500">共 {total} 篇</span>
        </div>

        {loading ? (
          <div className="p-8 text-center text-xs text-slate-500">加载文档列表中...</div>
        ) : docs.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500 space-y-2">
            <div>
              {syncStatusFilter === "FAILED" && activeTrack !== "RECYCLE"
                ? `当前「${activeTrack === "PUBLIC_GROUP" ? "公开问答轨" : "私密留档轨"}」暂无飞书同步失败条目（可切换另一轨道查看或清除筛选）。`
                : "当前视图暂无知识库文档"}
            </div>
            {syncStatusFilter === "FAILED" && activeTrack !== "RECYCLE" && (
              <div className="flex justify-center gap-2">
                <button
                  type="button"
                  onClick={() =>
                    setActiveTrack(
                      activeTrack === "PUBLIC_GROUP" ? "PRIVATE_OWNER" : "PUBLIC_GROUP",
                    )
                  }
                  className="rounded border border-slate-300 bg-white px-2.5 py-1 text-slate-700 hover:bg-slate-50"
                >
                  切换至{activeTrack === "PUBLIC_GROUP" ? "私密留档轨" : "公开问答轨"}排查
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setSyncStatusFilter("");
                    setSearchParams({});
                  }}
                  className="rounded border border-slate-300 bg-white px-2.5 py-1 text-slate-700 hover:bg-slate-50"
                >
                  查看全部同步状态
                </button>
              </div>
            )}
          </div>
        ) : (
          <div className="divide-y divide-slate-200">
            {docs.map((doc) => (
              <div key={doc.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <TrackBadge scope={doc.visibility_scope} compact />
                    <Link
                      to={`/kb/edit/${doc.id}`}
                      className="truncate text-sm font-semibold text-slate-900 hover:text-blue-700"
                    >
                      {doc.title}
                    </Link>
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-700">
                      {doc.status} · v{doc.current_version}
                    </span>
                    {doc.doc_kind === "TOPIC_DIGEST" && (
                      <span className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-800">
                        <Sparkles className="h-3 w-3" />
                        专题滚动摘要
                      </span>
                    )}
                    {activeTrack !== "RECYCLE" && (feishuStatus?.runtime_enabled || doc.feishu_sync_status === "FAILED") && (
                      doc.feishu_sync_status === "SYNCED" ? (
                        <span
                          title={`飞书已同步 · 节点 ${doc.feishu_node_id || "-"}`}
                          className="rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700"
                        >
                          飞书已同步
                        </span>
                      ) : doc.feishu_sync_status === "PENDING" ? (
                        <span className="rounded-full border border-blue-200 bg-blue-50 px-2 py-0.5 text-[11px] font-medium text-blue-700">
                          飞书排队中
                        </span>
                      ) : doc.feishu_sync_status === "FAILED" ? (
                        <span
                          title={doc.feishu_last_error || "飞书同步失败"}
                          className="rounded-full border border-red-300 bg-red-50 px-2 py-0.5 text-[11px] font-medium text-red-700"
                        >
                          飞书同步失败
                        </span>
                      ) : !doc.sync_external_enabled ? (
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
                          飞书外推关闭
                        </span>
                      ) : null
                    )}
                  </div>
                  <div className="text-xs text-slate-500 tabular-nums">
                    专题：{doc.topic_name || "未分类"} · 类型：{doc.doc_kind} · 更新于{" "}
                    {doc.updated_at}
                  </div>
                  {doc.feishu_sync_status === "FAILED" && doc.feishu_last_error && (
                    <div className="rounded bg-red-50 px-2 py-1 font-mono text-[11px] text-red-700">
                      飞书报错：{doc.feishu_last_error}
                    </div>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <Link
                    to={`/kb/edit/${doc.id}`}
                    className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 text-slate-700 hover:bg-slate-50"
                  >
                    <Edit3 className="h-3 w-3" />
                    编辑/发布
                  </Link>
                  <button
                    type="button"
                    onClick={() => setRelationDoc((prev) => (prev?.id === doc.id ? null : doc))}
                    className="inline-flex items-center gap-1 rounded border border-violet-200 bg-violet-50 px-2.5 py-1 text-violet-800 hover:bg-violet-100"
                  >
                    <GitFork className="h-3 w-3" />
                    同轨脉络
                  </button>

                  {activeTrack !== "RECYCLE" ? (
                    <>
                      {doc.doc_kind !== "PRIVATE_NOTE" && (
                        <button
                          type="button"
                          onClick={() => {
                            setMigrateTarget(doc);
                            setMigrateConfirmed(false);
                            setModalError(null);
                          }}
                          className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 text-slate-700 hover:bg-slate-50"
                        >
                          <ArrowRightLeft className="h-3 w-3" />
                          变更密级
                        </button>
                      )}
                      {(doc.status === "PUBLISHED" || doc.feishu_sync_status === "FAILED") && (
                        <button
                          type="button"
                          disabled={retryBusyId === doc.id}
                          onClick={async () => {
                            setRetryBusyId(doc.id);
                            setError(null);
                            try {
                              await kbApi.retryExport(doc.id);
                              setBanner(`已触发「${doc.title}」外部同步（本地 .md + 飞书队列）`);
                              await loadDocs();
                            } catch (err) {
                              setError(err instanceof Error ? err.message : "导出同步失败");
                            } finally {
                              setRetryBusyId(null);
                            }
                          }}
                          className={`inline-flex items-center gap-1 rounded border px-2 py-1 disabled:opacity-45 ${
                            doc.feishu_sync_status === "FAILED"
                              ? "border-red-300 bg-red-50 font-medium text-red-700 hover:bg-red-100"
                              : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                          }`}
                        >
                          <RefreshCw
                            className={`h-3 w-3 ${retryBusyId === doc.id ? "animate-spin" : ""}`}
                          />
                          {doc.feishu_sync_status === "FAILED" ? "重试飞书同步" : "同步导出"}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={async () => {
                          if (!window.confirm(`确定将「${doc.title}」移入 30 天回收站吗？移入后将立即退出默认检索。`)) {
                            return;
                          }
                          setError(null);
                          try {
                            await kbApi.recycle(doc.id);
                            await loadDocs();
                          } catch (err) {
                            setError(err instanceof Error ? err.message : "移入回收站失败");
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded border border-amber-200 bg-amber-50 px-2.5 py-1 text-amber-800 hover:bg-amber-100"
                      >
                        <Trash2 className="h-3 w-3" />
                        移入回收站
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        type="button"
                        onClick={async () => {
                          setError(null);
                          try {
                            await kbApi.restore(doc.id, false);
                            setBanner(`已将「${doc.title}」恢复为草稿`);
                            await loadDocs();
                          } catch (err) {
                            setError(err instanceof Error ? err.message : "恢复文档失败");
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded border border-green-300 bg-green-50 px-2.5 py-1 text-green-800 hover:bg-green-100"
                      >
                        <ArchiveRestore className="h-3 w-3" />
                        恢复草稿
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setPurgeTarget(doc);
                          setPurgeConfirmText("");
                          setCascadeChildren(false);
                          setModalError(null);
                        }}
                        className="inline-flex items-center gap-1 rounded bg-red-600 px-2.5 py-1 font-medium text-white hover:bg-red-700"
                      >
                        彻底粉碎
                      </button>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {relationDoc && (
        <RelatedKnowledgePanel
          docId={relationDoc.id}
          visibilityScope={relationDoc.visibility_scope}
        />
      )}

      {/* 层级 1 弹窗：密级迁移强警示 */}
      {migrateTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
          role="dialog"
          aria-modal="true"
        >
          <div className="w-full max-w-md rounded-lg border border-slate-200 bg-white shadow-xl overflow-hidden">
            <div className="flex items-center gap-2 border-b border-amber-200 bg-amber-50 px-5 py-3 text-amber-800">
              <AlertTriangle className="h-5 w-5 shrink-0" />
              <h3 className="text-sm font-semibold">
                确认迁移密级：{migrateTarget.visibility_scope} &rarr;{" "}
                {migrateTarget.visibility_scope === "PRIVATE_OWNER"
                  ? "PUBLIC_GROUP"
                  : "PRIVATE_OWNER"}
              </h3>
            </div>
            <div className="p-5 space-y-3 text-xs text-slate-600">
              <p>
                目标文档：<strong className="text-slate-900">{migrateTarget.title}</strong>
              </p>
              {migrateTarget.visibility_scope === "PRIVATE_OWNER" ? (
                <label className="flex items-start gap-2 rounded border border-amber-200 bg-amber-50 p-3 text-amber-900">
                  <input
                    type="checkbox"
                    checked={migrateConfirmed}
                    onChange={(e) => setMigrateConfirmed(e.target.checked)}
                    className="mt-0.5"
                  />
                  <span>
                    我已知晓：升格为公开轨后，全群成员在群内提问均可命中此内容。我已核查正文不含个人隐私与密钥。
                  </span>
                </label>
              ) : (
                <p>
                  降级为私密后，系统将原子清除公开向量库与公开 Markdown 目录中的对应副本（请留意此前外部同步可能已有查阅留痕）。
                </p>
              )}
              {modalError && (
                <div
                  role="alert"
                  className="rounded border border-red-200 bg-red-50 px-3 py-2 text-red-700"
                >
                  {modalError}
                </div>
              )}
            </div>
            <div className="flex justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
              <button
                type="button"
                disabled={modalBusy}
                onClick={() => {
                  setMigrateTarget(null);
                  setModalError(null);
                }}
                className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs disabled:opacity-50"
              >
                取消
              </button>
              <button
                type="button"
                disabled={
                  modalBusy ||
                  (migrateTarget.visibility_scope === "PRIVATE_OWNER" && !migrateConfirmed)
                }
                onClick={handleMigrateConfirm}
                className="rounded bg-blue-700 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
              >
                {modalBusy ? "迁移执行中..." : "确认执行原子迁移"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 层级 2 弹窗：彻底粉碎二次口令门禁 */}
      {purgeTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
          role="dialog"
          aria-modal="true"
        >
          <div className="w-full max-w-md rounded-lg border border-slate-200 bg-white shadow-xl overflow-hidden">
            <div className="flex items-center gap-2 border-b border-red-200 bg-red-50 px-5 py-3 text-red-700">
              <AlertTriangle className="h-5 w-5 shrink-0" />
              <h3 className="text-sm font-semibold">高危不可逆：四端彻底粉碎（Hard Purge）</h3>
            </div>
            <div className="p-5 space-y-3 text-xs text-slate-600">
              <p>
                将永久销毁关系库记录、双物理向量切片与本地 Markdown 文件，不可恢复！
              </p>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={cascadeChildren}
                  onChange={(e) => setCascadeChildren(e.target.checked)}
                />
                <span>同时连带销毁关联的主人私密批注子文档（默认解绑保留）</span>
              </label>
              <div>
                <div className="mb-1 text-slate-700">
                  请输入完整文档标题确认：
                  <code className="ml-1 rounded bg-slate-100 px-1.5 py-0.5 font-semibold text-red-700">
                    {purgeTarget.title}
                  </code>
                </div>
                <input
                  type="text"
                  value={purgeConfirmText}
                  onChange={(e) => setPurgeConfirmText(e.target.value)}
                  className="w-full rounded border border-slate-300 px-2.5 py-1.5 text-xs"
                />
              </div>
              {modalError && (
                <div
                  role="alert"
                  className="rounded border border-red-200 bg-red-50 px-3 py-2 text-red-700"
                >
                  {modalError}
                </div>
              )}
            </div>
            <div className="flex justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
              <button
                type="button"
                disabled={modalBusy}
                onClick={() => {
                  setPurgeTarget(null);
                  setModalError(null);
                }}
                className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs disabled:opacity-50"
              >
                取消
              </button>
              <button
                type="button"
                disabled={modalBusy || purgeConfirmText.trim() !== purgeTarget.title.trim()}
                onClick={handlePurgeConfirm}
                className="rounded bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-45"
              >
                {modalBusy ? "粉碎清理中..." : "确认彻底粉碎"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
