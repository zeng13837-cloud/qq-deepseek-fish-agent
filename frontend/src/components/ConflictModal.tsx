import { AlertTriangle, X } from "lucide-react";

interface ConflictModalProps {
  open: boolean;
  latestUpdatedAt: string;
  onPullLatest: () => void;
  onForceOverwrite: () => void;
  onCopyLocal: () => void;
  onClose: () => void;
}

export function ConflictModal({
  open,
  latestUpdatedAt,
  onPullLatest,
  onForceOverwrite,
  onCopyLocal,
  onClose,
}: ConflictModalProps) {
  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="并发保存冲突警告"
    >
      <div className="w-full max-w-lg rounded-lg border border-slate-200 bg-white shadow-xl">
        <div className="flex items-center justify-between border-b border-amber-200 bg-amber-50 px-5 py-3">
          <div className="flex items-center gap-2 text-amber-800">
            <AlertTriangle className="h-5 w-5" />
            <h3 className="text-[15px] font-semibold">检测到并发保存冲突（409）</h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-slate-500 hover:bg-amber-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-3 p-5 text-sm text-slate-600">
          <p>
            当前文档已在其他标签页或会话更新（服务端最新时间：
            <code className="ml-1 rounded bg-slate-100 px-1.5 py-0.5 text-xs tabular-nums text-slate-800">
              {latestUpdatedAt || "刚刚"}
            </code>
            ）。为避免静默覆盖他人编辑，已自动暂停自动暂存。
          </p>
        </div>

        <div className="flex flex-wrap justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
          <button
            type="button"
            onClick={onCopyLocal}
            className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
          >
            复制本地文本备用
          </button>
          <button
            type="button"
            onClick={onForceOverwrite}
            className="rounded-md border border-amber-300 bg-amber-50 px-3 py-1.5 text-xs font-medium text-amber-800 hover:bg-amber-100"
          >
            以本地版本覆盖服务端
          </button>
          <button
            type="button"
            onClick={onPullLatest}
            className="rounded-md bg-blue-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-800"
          >
            拉取服务端最新（本地备份到剪贴板）
          </button>
        </div>
      </div>
    </div>
  );
}
