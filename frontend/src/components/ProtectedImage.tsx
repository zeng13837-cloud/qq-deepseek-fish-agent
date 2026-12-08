import { Download, FileText, ImageOff } from "lucide-react";
import { useProtectedBlobUrl } from "../hooks/useProtectedBlobUrl";

interface ProtectedImageProps {
  attId: string;
  filename: string;
  attachmentType: string;
  hasLocalFile: boolean;
}

export function ProtectedImage({
  attId,
  filename,
  attachmentType,
  hasLocalFile,
}: ProtectedImageProps) {
  const previewPath = hasLocalFile ? `/api/v1/pipeline/attachments/${attId}/preview` : null;
  const { url, contentType, loading, error } = useProtectedBlobUrl(previewPath);

  if (!hasLocalFile) {
    return (
      <div className="flex items-center gap-2 rounded-md border border-slate-200 bg-slate-100 px-3 py-2 text-xs text-slate-600">
        <ImageOff className="h-4 w-4 shrink-0 text-slate-500" />
        <span>[原件未落盘或仅存链接元数据：{filename || attId}]</span>
      </div>
    );
  }

  if (loading) {
    return <div className="h-28 w-full animate-pulse rounded-md bg-slate-200" />;
  }

  if (error || !url) {
    return (
      <div className="flex items-center justify-between gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
        <span className="inline-flex items-center gap-1.5">
          <ImageOff className="h-4 w-4 shrink-0" />
          <span>[附件原件已失效或缺失：{filename || attId}]</span>
        </span>
      </div>
    );
  }

  if (contentType?.startsWith("image/") || attachmentType === "IMAGE") {
    return (
      <div className="overflow-hidden rounded-md border border-slate-200 bg-white">
        <img
          src={url}
          alt={filename || "原始群聊图片"}
          className="max-h-60 w-auto object-contain"
        />
        <div className="flex items-center justify-between border-t border-slate-100 bg-slate-50 px-2.5 py-1 text-xs text-slate-500">
          <span className="truncate">{filename || attId}</span>
          <a
            href={url}
            download={filename || `${attId}.png`}
            className="inline-flex items-center gap-1 text-blue-700 hover:underline"
          >
            <Download className="h-3 w-3" />
            下载
          </a>
        </div>
      </div>
    );
  }

  return (
    <div className="flex items-center justify-between gap-2 rounded-md border border-slate-200 bg-white px-3 py-2 text-xs text-slate-700">
      <span className="inline-flex items-center gap-2 truncate">
        <FileText className="h-4 w-4 shrink-0 text-slate-500" />
        <span className="truncate">{filename || attId}</span>
      </span>
      <a
        href={url}
        download={filename || attId}
        className="inline-flex shrink-0 items-center gap-1 rounded border border-slate-300 px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
      >
        <Download className="h-3 w-3" />
        下载安全副本
      </a>
    </div>
  );
}
