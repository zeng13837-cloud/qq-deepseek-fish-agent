import { GitFork, Link2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { type DocRelationEdge, kbApi } from "../api/kb";
import { ScopeBadge } from "./ScopeBadge";

interface RelatedKnowledgePanelProps {
  docId: string;
  visibilityScope: string;
}

/** 文档底部的同轨实体关联知识脉络区（0-Token 读取 entity_relations，公开严禁泄露私密）。 */
export function RelatedKnowledgePanel({ docId, visibilityScope }: RelatedKnowledgePanelProps) {
  const [relations, setRelations] = useState<DocRelationEdge[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    void kbApi
      .relations(docId, visibilityScope === "PUBLIC_GROUP")
      .then((res) => {
        if (active) setRelations(res.relations || []);
      })
      .catch(() => {
        if (active) setRelations([]);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [docId, visibilityScope]);

  return (
    <section className="dfy-surface rounded-lg border border-slate-200 bg-white p-4 space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <GitFork className="h-4 w-4 text-violet-600" />
          <h3 className="text-xs font-bold text-slate-900">同轨关联知识脉络区（entity_relations）</h3>
          <ScopeBadge scope={visibilityScope} compact />
        </div>
        <span className="text-[11px] text-slate-500">
          {loading ? "加载中..." : `共 ${relations.length} 条同轨关联边`}
        </span>
      </div>

      {relations.length === 0 ? (
        <div className="text-xs text-slate-500">
          暂无关联实体边；文档发布并配置专题/标签/关联附件后将自动建立同轨脉络。
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          {relations.map((edge) => {
            const isDocTarget = edge.target_type === "INSIGHT";
            return isDocTarget ? (
              <Link
                key={edge.id}
                to={`/kb/edit/${edge.target_id}`}
                className="inline-flex items-center gap-1.5 rounded-full border border-violet-200 bg-violet-50 px-3 py-1 text-xs font-medium text-violet-800 hover:bg-violet-100"
              >
                <Link2 className="h-3 w-3 shrink-0" />
                <span>
                  {edge.relation_type} · {edge.label}
                </span>
              </Link>
            ) : (
              <span
                key={edge.id}
                className="dfy-surface-subtle inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-700"
              >
                <span className="font-mono text-[10px] text-slate-500">{edge.target_type}</span>
                <span>{edge.label}</span>
              </span>
            );
          })}
        </div>
      )}
    </section>
  );
}
