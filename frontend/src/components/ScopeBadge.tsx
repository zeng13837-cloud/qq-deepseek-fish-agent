import { Globe, Lock } from "lucide-react";

interface ScopeBadgeProps {
  scope: string;
  compact?: boolean;
  className?: string;
}

/** 公开/私密双轨三重高对比徽章（图标 + 边框色系 + 显式文字），严防粉紫风格下误认。 */
export function ScopeBadge({ scope, compact = false, className = "" }: ScopeBadgeProps) {
  const isPublic = scope === "PUBLIC_GROUP" || scope === "PUBLIC_ONLY";
  const fullLabel = isPublic ? "公开轨 · 群内可见" : "私密轨 · 仅主人可见";
  const shortLabel = isPublic ? "公开" : "私密";

  return (
    <span
      title={fullLabel}
      aria-label={fullLabel}
      style={{
        color: isPublic ? "var(--track-public-fg)" : "var(--track-private-fg)",
        backgroundColor: isPublic ? "var(--track-public-bg)" : "var(--track-private-bg)",
        borderColor: isPublic ? "var(--track-public-border)" : "var(--track-private-border)",
      }}
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border font-semibold whitespace-nowrap ${
        compact ? "h-5 px-2 text-[11px]" : "h-6 px-2.5 text-xs"
      } ${className}`}
    >
      {isPublic ? (
        <Globe className="h-3 w-3 shrink-0" />
      ) : (
        <Lock className="h-3 w-3 shrink-0" />
      )}
      <span>{compact ? shortLabel : fullLabel}</span>
    </span>
  );
}
