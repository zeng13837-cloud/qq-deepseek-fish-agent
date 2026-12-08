import { ArrowLeft, Ban, Bot, History, RefreshCw, Rocket, Save } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiError } from "../api/client";
import type { RawAttachment, RawMessageItem } from "../api/ingest";
import { type KBChunkRow, type KBDocDetail, kbApi } from "../api/kb";
import { ConflictModal } from "../components/ConflictModal";
import { PipelineStepper } from "../components/PipelineStepper";
import { ProtectedImage } from "../components/ProtectedImage";
import { RelatedKnowledgePanel } from "../components/RelatedKnowledgePanel";
import { TeachingPopover } from "../components/TeachingPopover";
import { TrackBadge } from "../components/TrackBadge";
import { useDraftRecovery } from "../hooks/useDraftRecovery";

export function DocEditorPage() {
  const { docId = "" } = useParams<{ docId: string }>();
  const [doc, setDoc] = useState<KBDocDetail | null>(null);
  const [rawEvidence, setRawEvidence] = useState<{
    messages: RawMessageItem[];
    attachments: RawAttachment[];
  }>({ messages: [], attachments: [] });
  const [chunks, setChunks] = useState<KBChunkRow[]>([]);

  const [title, setTitle] = useState("");
  const [publicMd, setPublicMd] = useState("");
  const [privateMd, setPrivateMd] = useState("");
  const [topicName, setTopicName] = useState("");
  const [syncExternal, setSyncExternal] = useState(true);
  const [targetTokens, setTargetTokens] = useState(450);
  const [overlapTokens, setOverlapTokens] = useState(80);
  const [changeSummary, setChangeSummary] = useState("");

  const [isDirty, setIsDirty] = useState(false);
  const [autosaveStatus, setAutosaveStatus] = useState<string>("就绪");
  const [expectedUpdatedAt, setExpectedUpdatedAt] = useState<string | null>(null);
  const [conflictOpen, setConflictOpen] = useState(false);
  const [conflictLatestTs, setConflictLatestTs] = useState("");
  const [busy, setBusy] = useState(false);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const autosaveTimer = useRef<number | null>(null);
  const expectedUpdatedAtRef = useRef<string | null>(null);

  const hydrateDoc = useCallback((d: KBDocDetail) => {
    setDoc(d);
    const auto = d.auto_saved_draft || {};
    setTitle(String(auto.title ?? d.title));
    setPublicMd(String(auto.public_content_md ?? d.public_content_md));
    setPrivateMd(String(auto.private_note_md ?? d.private_note_md));
    setTopicName(String(auto.topic_name ?? d.topic_name ?? ""));
    setSyncExternal(d.sync_external_enabled);
    setExpectedUpdatedAt(d.updated_at);
    expectedUpdatedAtRef.current = d.updated_at;
    setIsDirty(false);
    setAutosaveStatus(
      Object.keys(auto).length > 0 ? "已载入上次自动暂存草稿" : `服务端游标 ${d.updated_at}`,
    );
  }, []);

  const loadAll = useCallback(async () => {
    if (!docId) return;
    setError(null);
    try {
      const [detail, ev, ch] = await Promise.all([
        kbApi.get(docId),
        kbApi.rawEvidence(docId),
        kbApi.chunks(docId),
      ]);
      hydrateDoc(detail);
      setRawEvidence({ messages: ev.messages, attachments: ev.attachments });
      setChunks(ch.chunks);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载双轨编辑器失败");
    }
  }, [docId, hydrateDoc]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const getDraftSnapshot = useCallback(
    () => ({
      title,
      public_content_md: publicMd,
      private_note_md: privateMd,
      topic_name: topicName,
    }),
    [title, publicMd, privateMd, topicName],
  );

  const { pendingRecovery, dismissRecovery } = useDraftRecovery(
    `kb_doc_${docId}`,
    `/kb/edit/${docId}`,
    isDirty,
    getDraftSnapshot,
    expectedUpdatedAt,
  );

  // 1.8s 防抖自动暂存 + expected_updated_atRef 乐观锁（避免更新游标触发无限 1.8s 轮询）
  useEffect(() => {
    if (!isDirty || !docId || conflictOpen) return;
    if (autosaveTimer.current) window.clearTimeout(autosaveTimer.current);
    autosaveTimer.current = window.setTimeout(async () => {
      setAutosaveStatus("正在自动暂存...");
      try {
        const res = await kbApi.autosave(docId, getDraftSnapshot(), expectedUpdatedAtRef.current);
        expectedUpdatedAtRef.current = res.saved_at;
        setExpectedUpdatedAt(res.saved_at);
        setIsDirty(false);
        setAutosaveStatus(`已自动暂存 ${res.saved_at}`);
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          const latest =
            typeof err.detail === "object" && err.detail.latest_updated_at
              ? String(err.detail.latest_updated_at)
              : "";
          setConflictLatestTs(latest);
          setConflictOpen(true);
          setAutosaveStatus("检测到并发冲突，已暂停自动暂存");
        } else {
          setAutosaveStatus("自动暂存失败，本地草稿已保留");
        }
      }
    }, 1800);
    return () => {
      if (autosaveTimer.current) window.clearTimeout(autosaveTimer.current);
    };
  }, [isDirty, docId, conflictOpen, getDraftSnapshot]);

  const performSave = async (overrideTs?: string | null): Promise<boolean> => {
    if (!doc) return false;
    try {
      const updated = await kbApi.update(doc.id, {
        title: title.trim() || doc.title,
        public_content_md: publicMd,
        private_note_md: privateMd,
        visibility_scope: doc.visibility_scope,
        doc_kind: doc.doc_kind,
        topic_name: topicName,
        tags: doc.tags,
        maturity_status: doc.maturity_status,
        source_raw_msg_ids: doc.source_raw_msg_ids,
        source_att_ids: doc.source_att_ids,
        dynamic_metadata: doc.dynamic_metadata,
        sync_external_enabled: syncExternal,
        chunk_strategy_id: doc.chunk_strategy_id,
        chunk_strategy_version: doc.chunk_strategy_version,
        expected_updated_at: overrideTs !== undefined ? overrideTs : expectedUpdatedAtRef.current,
      });
      hydrateDoc(updated);
      dismissRecovery();
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const latest =
          typeof err.detail === "object" && err.detail.latest_updated_at
            ? String(err.detail.latest_updated_at)
            : "";
        setConflictLatestTs(latest);
        setConflictOpen(true);
      } else {
        setError(err instanceof Error ? err.message : "保存失败");
      }
      return false;
    }
  };

  const handleSave = async (overrideTs?: string | null) => {
    setBusy(true);
    setError(null);
    setBanner(null);
    try {
      const ok = await performSave(overrideTs);
      if (ok) {
        setBanner("同源双轨内容已保存至数据库真相源（未自动发布）");
      }
    } finally {
      setBusy(false);
    }
  };

  const handlePublish = async () => {
    if (!doc) return;
    setBusy(true);
    setError(null);
    setBanner(null);
    try {
      const saved = await performSave();
      if (!saved) return;
      await kbApi.publish(doc.id, {
        strategy_id: doc.chunk_strategy_id,
        target_tokens: targetTokens,
        overlap_tokens: overlapTokens,
        change_summary: changeSummary.trim() || "Web 后台编辑定稿发布",
      });
      setChangeSummary("");
      setBanner("已完成切片、双库向量化并导出本地 Markdown！");
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "发布失败");
    } finally {
      setBusy(false);
    }
  };

  const handleCopyLocal = () => {
    void navigator.clipboard?.writeText(JSON.stringify(getDraftSnapshot(), null, 2));
    setBanner("已复制当前编辑草稿 JSON 至剪贴板");
  };

  if (!doc) {
    return (
      <div className="p-8 text-center text-xs text-slate-500">
        {error ? <span className="text-red-700">{error}</span> : "正在载入双轨编辑器..."}
      </div>
    );
  }

  const docPhase = (doc as KBDocDetail & { phase?: string }).phase;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Link
            to="/kb"
            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            返回知识库
          </Link>
          <TrackBadge scope={doc.visibility_scope} />
          {docPhase && (
            <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-medium text-slate-700">
              时期: {docPhase}
            </span>
          )}
          <span className="font-mono text-xs text-slate-500">{autosaveStatus}</span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() =>
              window.dispatchEvent(
                new CustomEvent("dafeiyu:floating-ask", {
                  detail: {
                    targetId: doc.id,
                    label: title || doc.title,
                    question: `请结合当前文档《${title || doc.title}》分析双轨隔离与切片结构。`,
                  },
                }),
              )
            }
            className="inline-flex items-center gap-1.5 rounded-md border border-violet-300 bg-violet-50 px-3 py-1.5 text-xs font-medium text-violet-800 hover:bg-violet-100"
          >
            <Bot className="h-3.5 w-3.5" />
            <span>唤起悬浮智能体诊断此文档</span>
          </button>
          <PipelineStepper currentStep={doc.pipeline_step} />
        </div>
      </div>

      {pendingRecovery && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs text-amber-900">
          <span>
            检测到登录失效前的本地紧急暂存草稿（{pendingRecovery.savedAt}），是否一键恢复到编辑器？
          </span>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={dismissRecovery}
              className="rounded border border-amber-300 bg-white px-2.5 py-1"
            >
              丢弃
            </button>
            <button
              type="button"
              onClick={() => {
                const p = pendingRecovery.payload as {
                  title?: string;
                  public_content_md?: string;
                  private_note_md?: string;
                  topic_name?: string;
                };
                if (p.title) setTitle(p.title);
                if (p.public_content_md !== undefined) setPublicMd(p.public_content_md);
                if (p.private_note_md !== undefined) setPrivateMd(p.private_note_md);
                if (p.topic_name !== undefined) setTopicName(p.topic_name);
                setIsDirty(true);
                dismissRecovery();
              }}
              className="rounded bg-amber-700 px-2.5 py-1 font-medium text-white"
            >
              一键恢复草稿
            </button>
          </div>
        </div>
      )}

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

      {/* 左原始证据 + 右同源双轨编辑 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <section className="lg:col-span-5 rounded-lg border border-slate-200 bg-slate-50/70 p-4 space-y-3 max-h-[760px] overflow-y-auto">
          <h2 className="text-xs font-semibold text-slate-800">
            左栏 · 一键穿透原始聊天证据 ({rawEvidence.messages.length} 条消息)
          </h2>
          {rawEvidence.messages.length === 0 ? (
            <div className="rounded border border-dashed border-slate-300 bg-white p-4 text-xs text-slate-500">
              此文档为手工新建或独立上传，无关联群聊消息。
            </div>
          ) : (
            rawEvidence.messages.map((m) => (
              <div key={m.id} className="rounded border border-slate-200 bg-white p-3 space-y-2 text-xs">
                <div className="flex justify-between text-slate-500">
                  <span className="font-semibold text-slate-800">{m.display_sender}</span>
                  <span className="font-mono tabular-nums">
                    {new Date(Number(m.msg_timestamp) * 1000).toLocaleString("zh-CN")}
                  </span>
                </div>
                <div className="whitespace-pre-wrap text-sm text-slate-800">{m.plain_text}</div>
                {m.attachments.map((att) => (
                  <ProtectedImage
                    key={att.id}
                    attId={att.id}
                    filename={att.original_filename || att.id}
                    attachmentType={att.attachment_type}
                    hasLocalFile={Boolean(att.local_rel_path)}
                  />
                ))}
              </div>
            ))
          )}

          {/* 真实已入库切片预览 */}
          <div className="border-t border-slate-200 pt-3 space-y-2">
            <h3 className="text-xs font-semibold text-slate-800">
              当前生效切片明细 ({chunks.length} 块)
            </h3>
            {chunks.map((c) => (
              <div key={c.id} className="rounded border border-slate-200 bg-white p-2.5 text-xs">
                <div className="mb-1 flex justify-between font-mono text-[11px] text-slate-500">
                  <span>
                    {c.visibility_scope} · #{c.chunk_index + 1}
                  </span>
                  <span>{c.token_count} Tokens</span>
                </div>
                <div className="whitespace-pre-wrap text-slate-700">{c.content}</div>
              </div>
            ))}
          </div>
        </section>

        <section className="lg:col-span-7 rounded-lg border border-slate-200 bg-white p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
              <span>右栏 · 同源双轨编辑与定稿切片</span>
              <TeachingPopover tipKey="dual_track_isolation" align="right" />
            </div>
            <label className="inline-flex items-center gap-1.5 text-xs text-slate-700">
              <input
                type="checkbox"
                checked={syncExternal}
                onChange={(e) => {
                  setSyncExternal(e.target.checked);
                  setIsDirty(true);
                }}
              />
              <span>单条【同步外部知识库】开关</span>
              <span className="text-[11px] text-slate-500">
                （{syncExternal
                  ? `定稿后按 ${doc.visibility_scope === "PUBLIC_GROUP" ? "公开轨" : "私密轨"} 单向同步`
                  : "已关闭外部同步"}）
              </span>
            </label>
          </div>

          {doc.status === "DEPRECATED" && (
            <div className="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
              文档已标记为过时废弃（DEPRECATED）：默认检索已排除，飞书对应节点将保留链接并自动前置{" "}
              <code className="font-mono">[已废弃]</code> 警示头。
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="doc-editor-title" className="mb-1 block text-xs font-medium text-slate-700">
                标题
              </label>
              <input
                id="doc-editor-title"
                type="text"
                value={title}
                onChange={(e) => {
                  setTitle(e.target.value);
                  setIsDirty(true);
                }}
                className="w-full rounded border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="doc-editor-topic" className="mb-1 block text-xs font-medium text-slate-700">
                归属专题
              </label>
              <input
                id="doc-editor-topic"
                type="text"
                value={topicName}
                onChange={(e) => {
                  setTopicName(e.target.value);
                  setIsDirty(true);
                }}
                className="w-full rounded border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
          </div>

          <div
            className={`rounded-md border p-3 ${
              doc.visibility_scope === "PUBLIC_GROUP" ? "border-teal-300" : "border-violet-300"
            }`}
          >
            <label htmlFor="doc-editor-public-md" className="mb-1 block text-xs font-semibold text-slate-800">
              主体 Markdown 正文（{doc.visibility_scope === "PUBLIC_GROUP" ? "公开轨" : "私密轨"}）
            </label>
            <textarea
              id="doc-editor-public-md"
              rows={8}
              value={publicMd}
              onChange={(e) => {
                setPublicMd(e.target.value);
                setIsDirty(true);
              }}
              className="w-full rounded border border-slate-200 p-2.5 text-sm leading-relaxed"
            />
          </div>

          <div className="rounded-md border border-violet-300 bg-violet-50/40 p-3">
            <label htmlFor="doc-editor-private-md" className="mb-1 block text-xs font-semibold text-violet-900">
              主人私密批注区（物理隔离写入独立 PRIVATE_NOTE）
            </label>
            <textarea
              id="doc-editor-private-md"
              rows={4}
              value={privateMd}
              onChange={(e) => {
                setPrivateMd(e.target.value);
                setIsDirty(true);
              }}
              className="w-full rounded border border-violet-200 bg-white p-2.5 text-sm leading-relaxed"
            />
          </div>

          <div className="grid grid-cols-1 gap-3 rounded-md bg-slate-50 p-3 sm:grid-cols-3 text-xs">
            <label>
              <span className="block font-medium text-slate-600">Target Tokens</span>
              <input
                type="number"
                min={40}
                max={4000}
                value={targetTokens}
                onChange={(e) => setTargetTokens(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
              />
            </label>
            <label>
              <span className="block font-medium text-slate-600">Overlap Tokens</span>
              <input
                type="number"
                min={0}
                max={2000}
                value={overlapTokens}
                onChange={(e) => setOverlapTokens(Number(e.target.value))}
                className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono"
              />
            </label>
            <label>
              <span className="block font-medium text-slate-600">本次变更摘要</span>
              <input
                type="text"
                placeholder="例如：补充实测参数"
                value={changeSummary}
                onChange={(e) => setChangeSummary(e.target.value)}
                className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1"
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-3">
            <button
              type="button"
              disabled={busy}
              onClick={async () => {
                const msg = isDirty
                  ? "当前页面尚有未保存草稿改动；直接标为废弃将仅基于已落库版本标记。确定将此文档标为过时废弃吗？"
                  : "确定将此文档标为过时废弃吗？废弃后默认检索会自动排除此条目。";
                if (!window.confirm(msg)) {
                  return;
                }
                setBusy(true);
                setError(null);
                try {
                  await kbApi.deprecate(doc.id, "Web 后台手工标为过时");
                  setBanner("文档已标记为过时废弃（DEPRECATED）");
                  await loadAll();
                } catch (err) {
                  setError(err instanceof Error ? err.message : "废弃操作失败");
                } finally {
                  setBusy(false);
                }
              }}
              className="inline-flex items-center gap-1 rounded border border-amber-300 bg-amber-50 px-3 py-1.5 text-xs font-medium text-amber-800 hover:bg-amber-100"
            >
              <Ban className="h-3.5 w-3.5" />
              标为过时废弃
            </button>

            <div className="flex gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleSave()}
                className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-3.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <Save className="h-3.5 w-3.5" />
                仅保存草稿
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={handlePublish}
                className="inline-flex items-center gap-1 rounded bg-blue-700 px-4 py-1.5 text-xs font-medium text-white hover:bg-blue-800 disabled:opacity-50"
              >
                <Rocket className="h-3.5 w-3.5" />
                {busy ? "切片入库中..." : "定稿发布（切片 + 向量 + Markdown）"}
              </button>
            </div>
          </div>

          {/* 外部协同与飞书双 Wiki 映射明细（V1 单向只读外推） */}
          <div className="border-t border-slate-200 pt-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <div className="text-xs font-semibold text-slate-800">
                外部协同映射明细（单向同步：本地真相源 → Markdown / 飞书双 Wiki）
              </div>
              <button
                type="button"
                disabled={busy || doc.status === "DRAFT" || doc.status === "RECYCLE_BIN"}
                onClick={async () => {
                  setBusy(true);
                  setError(null);
                  try {
                    await kbApi.retryExport(doc.id);
                    setBanner("已触发外部同步重试（本地 Markdown 实时更新，飞书异步队列已入队）");
                    await loadAll();
                  } catch (err) {
                    setError(err instanceof Error ? err.message : "外部同步重试失败");
                  } finally {
                    setBusy(false);
                  }
                }}
                className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-45"
              >
                <RefreshCw className="h-3 w-3" />
                <span>立即重试同步</span>
              </button>
            </div>
            {doc.external_syncs.length === 0 ? (
              <div className="rounded bg-slate-50 px-3 py-2 text-xs text-slate-500">
                尚未产生外部同步映射（定稿发布且勾选“同步外部知识库”后自动生成）。
              </div>
            ) : (
              <div className="space-y-2 text-xs">
                {doc.external_syncs.map((s) => (
                  <div
                    key={s.id}
                    className={`rounded border p-2.5 ${
                      s.sync_status === "FAILED"
                        ? "border-red-200 bg-red-50/50"
                        : "border-slate-200 bg-slate-50"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono font-semibold text-slate-900">{s.adapter_name}</span>
                        {s.visibility_scope && <TrackBadge scope={s.visibility_scope} compact />}
                        <span
                          className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-medium ${
                            s.sync_status === "SYNCED"
                              ? "bg-emerald-100 text-emerald-800"
                              : s.sync_status === "PENDING"
                                ? "bg-blue-100 text-blue-800"
                                : s.sync_status === "FAILED"
                                  ? "bg-red-100 text-red-800"
                                  : "bg-slate-200 text-slate-700"
                          }`}
                        >
                          {s.sync_status}
                        </span>
                      </div>
                      <span className="font-mono text-[11px] text-slate-500">
                        节点: {s.external_node_id || "（未分配）"} · {s.synced_at || s.updated_at}
                      </span>
                    </div>
                    {s.last_error && (
                      <div className="mt-1.5 rounded bg-red-100/70 px-2 py-1 font-mono text-[11px] text-red-800">
                        {s.last_error}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 历史版本快照 */}
          <div className="border-t border-slate-200 pt-3">
            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-slate-800">
              <History className="h-3.5 w-3.5" />
              文档版本快照 ({doc.versions.length})
            </div>
            <div className="max-h-36 space-y-1.5 overflow-y-auto text-xs">
              {doc.versions.map((v) => (
                <div
                  key={v.id}
                  className="flex items-center justify-between rounded bg-slate-50 px-3 py-1.5"
                >
                  <span>
                    <strong className="font-mono">v{v.version_no}</strong> ·{" "}
                    {v.change_summary || "定稿发布"}
                  </span>
                  <span className="font-mono text-[11px] tabular-nums text-slate-500">
                    {v.created_at}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </section>
      </div>

      {/* 同轨关联知识脉络区（0-Token 严格物理分轨） */}
      <RelatedKnowledgePanel docId={doc.id} visibilityScope={doc.visibility_scope} />

      <ConflictModal
        open={conflictOpen}
        latestUpdatedAt={conflictLatestTs}
        onCopyLocal={handleCopyLocal}
        onForceOverwrite={() => {
          setConflictOpen(false);
          void handleSave(conflictLatestTs || null);
        }}
        onPullLatest={() => {
          handleCopyLocal();
          setConflictOpen(false);
          void loadAll();
        }}
        onClose={() => setConflictOpen(false)}
      />
    </div>
  );
}
