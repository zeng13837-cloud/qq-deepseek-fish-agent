import type { VisibilityScope } from "../api/kb";
import { ScopeBadge } from "./ScopeBadge";

interface TrackBadgeProps {
  scope: VisibilityScope | string;
  compact?: boolean;
}

export function TrackBadge({ scope, compact = false }: TrackBadgeProps) {
  return <ScopeBadge scope={scope} compact={compact} />;
}
