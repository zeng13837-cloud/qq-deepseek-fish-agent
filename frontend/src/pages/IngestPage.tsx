import { FilePlus2, FolderSearch, RefreshCw, Upload } from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { type IngestStatusResponse, type RawMessageItem, ingestApi } from "../api/ingest";
import { TrackBadge } from "../components/TrackBadge";

export function IngestPage() {
  const [statusData, setStatusData] = useState<IngestStatusResponse | null>(null);
  const [messages, setMessages] = useState<RawMessageItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [scopeFilter, setScopeFilter] = useState<string>("");
  const [noteTitle, setNoteTitle] = useState("");
  const [noteContent, setNoteContent] = useState("");
  const [noteScope, setNoteScope] = useState<"PUBLIC_GROUP" | "PRIVATE_OWNER">("PRIVATE_OWNER");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploadScope, setUploadScope] = useState<"PUBLIC_GROUP" | "PRIVATE_OWNER">("PRIVATE_OWNER");
  const [uploadNote, setUploadNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setError(null);
    try {
      const [sRes, mRes] = await Promise.all([
        ingestApi.status(),
        ingestApi.messages({
          status: statusFilter || undefined,
          visibility_scope: scopeFilter || undefined,
          limit: 50,
        }),
      ]);
      setStatusData(sRes);
      setMessages(mRes.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载采集通道状态失败");
    }
  }, [statusFilter, scopeFilter]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleBackfill = async () => {
    if (!window.confirm("确定触发断点补拉历史群消息吗？系统会按 onebot_message_id 自动幂等去重。")) {
      return;
    }
    setBusy("backfill");
    setError(null);
    setBanner(null);
    try {
      const res = await ingestApi.backfill();
      setBanner(`断点补拉完成：${JSON.stringify(res)}`);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "补拉触发失败");
    } finally {
      setBusy(null);
    }
  };

  const handleScanFiles = async () => {
    setBusy("scan");
    setError(null);
    setBanner(null);
    try {
      const res = await ingestApi.scanGroupFiles();
      setBanner(`存量群文件 0-Token 扫描完成：${JSON.stringify(res)}`);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "扫描群文件失败（确认 OneBot 已连接）");
    } finally {
      setBusy(null);
    }
  };

  const handleCreateNote = async (e: FormEvent) => {
    e.preventDefault();
    if (!noteContent.trim()) return;
    setBusy("note");
    setError(null);
    try {
      await ingestApi.createNote({
        title: noteTitle.trim() || "Web 手工灵感笔记",
        content: noteContent.trim(),
        visibility_scope: noteScope,
      });
      setNoteTitle("");
      setNoteContent("");
      setBanner("手工笔记已进入待审箱（0-Token 落盘）");
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "写入笔记失败");
    } finally {
      setBusy(null);
    }
  };

  const handleUpload = async (e: FormEvent) => {
    e.preventDefault();
    if (!uploadFile) return;
    if (uploadFile.size > 50 * 1024 * 1024) {
      setError("文件体积超过 50MB 防爆盘上限，请压缩或拆分后上传");
      return;
    }
    setBusy("upload");
    setError(null);
    try {
      await ingestApi.uploadFile(uploadFile, uploadScope, uploadNote);
      setUploadFile(null);
      setUploadNote("");
      setBanner("文档已安全分块落盘并进入待审箱");
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "上传失败");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-slate-900">采集通道与历史补拉台</h1>
          <p className="mt-0.5 text-xs text-slate-500">
            OneBot 反向 WS 监听状态、历史断连补拉（幂等去重）、存量群文件扫描与 Web 手工录入（全程 0-Token）。
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            disabled={busy !== null}
            onClick={handleBackfill}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span>{busy === "backfill" ? "补拉中..." : "手动断点补拉"}</span>
          </button>
          <button
            type="button"
            disabled={busy !== null}
            onClick={handleScanFiles}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <FolderSearch className="h-3.5 w-3.5" />
            <span>{busy === "scan" ? "扫描中..." : "0-Token 扫描群文件"}</span>
          </button>
        </div>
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

      {/* 通道状态概览 */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <div className="rounded-lg border border-slate-200 bg-white p-4 text-xs">
          <div className="text-slate-500">绑定群与角色权限</div>
          <div className="mt-1.5 text-sm font-semibold text-slate-900">
            {statusData?.group_profile?.group_name || "默认孵化群"} (
            {statusData?.group_profile?.bot_group_role || "UNKNOWN"})
          </div>
          <div className="mt-1 text-slate-500">
            上次补拉：{statusData?.group_profile?.last_backfill_time || "尚未执行"}
          </div>
        </div>
        <div className="rounded-lg border border-slate-200 bg-white p-4 text-xs">
          <div className="text-slate-500">已录原始消息 & 附件池</div>
          <div className="mt-1.5 font-mono text-sm font-semibold tabular-nums text-slate-900">
            {statusData?.totals.raw_messages ?? 0} 消息 / {statusData?.totals.raw_attachments ?? 0} 附件
          </div>
          <div className="mt-1 text-slate-500">单附件防爆盘上限 50MB</div>
        </div>
        <div className="rounded-lg border border-slate-200 bg-white p-4 text-xs">
          <div className="text-slate-500">补拉缺口检测</div>
          <div className="mt-1.5 text-sm font-semibold text-slate-900">
            {String(statusData?.backfill?.last_result || "IDLE")}
          </div>
          <div className="mt-1 text-slate-500">若 QQ 夜间长时间断网，可通过下方手工上传兜底</div>
        </div>
      </div>

      {/* 手工笔记 & 文件上传 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <form onSubmit={handleCreateNote} className="rounded-lg border border-slate-200 bg-white p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <FilePlus2 className="h-4 w-4 text-blue-700" />
              手工新建闪念/笔记入待审箱
            </h2>
            <select
              value={noteScope}
              onChange={(e) => setNoteScope(e.target.value as "PUBLIC_GROUP" | "PRIVATE_OWNER")}
              className="rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="PRIVATE_OWNER">私密轨 · 仅主人</option>
              <option value="PUBLIC_GROUP">公开轨 · 群内可见</option>
            </select>
          </div>
          <input
            type="text"
            placeholder="标题（可选）"
            value={noteTitle}
            onChange={(e) => setNoteTitle(e.target.value)}
            className="w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
          />
          <textarea
            rows={3}
            required
            placeholder="粘贴零散灵感、会议记录或线下讨论内容..."
            value={noteContent}
            onChange={(e) => setNoteContent(e.target.value)}
            className="w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
          />
          <button
            type="submit"
            disabled={busy !== null}
            className="rounded-md bg-blue-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-blue-800 disabled:opacity-50"
          >
            写入待审箱
          </button>
        </form>

        <form onSubmit={handleUpload} className="rounded-lg border border-slate-200 bg-white p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
              <Upload className="h-4 w-4 text-blue-700" />
              上传本地文档 / 聊天记录（&le; 50MB）
            </h2>
            <select
              value={uploadScope}
              onChange={(e) => setUploadScope(e.target.value as "PUBLIC_GROUP" | "PRIVATE_OWNER")}
              className="rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="PRIVATE_OWNER">私密轨 · 仅主人</option>
              <option value="PUBLIC_GROUP">公开轨 · 群内可见</option>
            </select>
          </div>
          <input
            type="file"
            accept=".pdf,.docx,.xlsx,.csv,.txt,.md,.json,.png,.jpg,.jpeg,.webp"
            onChange={(e) => setUploadFile(e.target.files?.[0] || null)}
            className="block w-full text-xs text-slate-600 file:mr-3 file:rounded-md file:border file:border-slate-300 file:bg-slate-50 file:px-3 file:py-1.5 file:text-xs file:font-medium"
          />
          <input
            type="text"
            placeholder="备注说明（可选）"
            value={uploadNote}
            onChange={(e) => setUploadNote(e.target.value)}
            className="w-full rounded-md border border-slate-300 px-3 py-1.5 text-sm"
          />
          <button
            type="submit"
            disabled={!uploadFile || busy !== null}
            className="rounded-md bg-blue-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-blue-800 disabled:opacity-50"
          >
            {busy === "upload" ? "上传落盘中..." : "安全流式上传"}
          </button>
        </form>
      </div>

      {/* 只读原始消息溯源流 */}
      <section className="rounded-lg border border-slate-200 bg-white">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-5 py-3">
          <h2 className="text-sm font-semibold text-slate-900">只读原始消息溯源流</h2>
          <div className="flex gap-2">
            <select
              value={scopeFilter}
              onChange={(e) => setScopeFilter(e.target.value)}
              className="rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="">全部作用域</option>
              <option value="PUBLIC_GROUP">PUBLIC_GROUP</option>
              <option value="PRIVATE_OWNER">PRIVATE_OWNER</option>
            </select>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="rounded border border-slate-300 px-2 py-1 text-xs"
            >
              <option value="">全部状态</option>
              <option value="UNPROCESSED">待处理</option>
              <option value="AI_SCREENED">已初筛</option>
              <option value="IN_CLEANING">清洗中</option>
              <option value="ARCHIVED_TO_KB">已入库</option>
              <option value="DEFERRED">搁置</option>
              <option value="IGNORED_NOISE">已忽略</option>
            </select>
          </div>
        </div>

        {messages.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">
            当前筛选条件下暂无原始消息。可通过上方手工笔记、上传文件或等待 OneBot 群消息入库。
          </div>
        ) : (
          <div className="divide-y divide-slate-200">
            {messages.map((m) => (
              <div key={m.id} className="flex flex-col gap-1 px-5 py-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <TrackBadge scope={m.visibility_scope} compact />
                    <span className="font-semibold text-slate-800">
                      {m.custom_alias || m.sender_card_snapshot || m.source_type}
                    </span>
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-600">
                      {m.status}
                    </span>
                  </div>
                  <span className="font-mono text-[11px] tabular-nums text-slate-500">
                    {new Date(Number(m.msg_timestamp) * 1000).toLocaleString("zh-CN")}
                  </span>
                </div>
                <div className="whitespace-pre-wrap text-sm text-slate-800">{m.plain_text}</div>
                {m.attachments.length > 0 && (
                  <div className="text-[11px] text-blue-700">
                    关联附件 {m.attachments.length} 个（请在「待审箱与清洗台」安全预览与解析）
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
