import type { LabDlIntuitionResponse, LabSandboxCompareResponse } from "../../api/labV2";

/**
 * 原生 SVG 1：控制变量沙盒得分对比分解图（Baseline vs Experiment 真实向量/BM25/精排占比）
 * 100% 绑定后端真实 hits 分数，绝不伪造数据。
 */
export function SandboxScoreBarsSvg({ compare }: { compare: LabSandboxCompareResponse }) {
  const bTop = compare.baseline.hits.slice(0, 4);
  const eTop = compare.experiment.hits.slice(0, 4);
  const rows = Math.max(bTop.length, eTop.length);

  if (rows === 0) {
    return (
      <div className="rounded-md border border-dashed border-slate-300 p-4 text-center text-xs text-slate-500">
        当前检索暂无命中分片，请尝试降低 min_score 或补充发布文档后再对比。
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <div className="flex flex-wrap items-center gap-3">
          <span className="inline-flex items-center gap-1">
            <span className="h-2.5 w-2.5 rounded-xs" style={{ backgroundColor: "var(--chart-vec)" }} />
            向量相似度
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-2.5 w-2.5 rounded-xs" style={{ backgroundColor: "var(--chart-bm25)" }} />
            BM25 关键词分
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-2.5 w-2.5 rounded-xs" style={{ backgroundColor: "var(--chart-rrf)" }} />
            精排分 / 融合得分
          </span>
        </div>
        {compare.golden_delta !== null && (
          <span
            className={`rounded-full px-2.5 py-0.5 font-mono font-semibold ${
              compare.golden_delta >= 0
                ? "bg-emerald-100 text-emerald-800"
                : "bg-rose-100 text-rose-800"
            }`}
          >
            黄金题 Delta: {compare.golden_delta >= 0 ? "+" : ""}
            {(compare.golden_delta * 100).toFixed(2)}%
          </span>
        )}
      </div>

      <svg
        viewBox={`0 0 720 ${rows * 56 + 24}`}
        className="w-full overflow-visible"
        role="img"
        aria-label="控制变量对照组与实验组召回得分对比图"
      >
        {Array.from({ length: rows }).map((_, i) => {
          const y = i * 56 + 10;
          const b = bTop[i];
          const e = eTop[i];
          const bScore = b ? Math.min(1, b.rerank_score ?? b.fused_score) : 0;
          const eScore = e ? Math.min(1, e.rerank_score ?? e.fused_score) : 0;
          return (
            <g key={i} transform={`translate(0, ${y})`}>
              <text x={0} y={13} fill="var(--chart-axis)" fontSize="11" fontWeight="600">
                Rank #{i + 1}
              </text>

              {/* Baseline 组 */}
              <text x={68} y={13} fill="var(--text-muted)" fontSize="10">
                基线: {b ? b.title.slice(0, 14) : "-"}
              </text>
              <rect
                x={210}
                y={4}
                width={200}
                height={12}
                rx={3}
                fill="var(--chart-grid)"
                opacity={0.45}
              />
              {b && (
                <>
                  <rect
                    x={210}
                    y={4}
                    width={Math.max(4, b.vec_score * 100)}
                    height={12}
                    rx={2}
                    fill="var(--chart-vec)"
                  />
                  <rect
                    x={210 + b.vec_score * 100}
                    y={4}
                    width={Math.max(0, b.bm25_score * 100)}
                    height={12}
                    rx={2}
                    fill="var(--chart-bm25)"
                  />
                  <text x={418} y={13} fill="var(--chart-axis)" fontSize="10" fontFamily="monospace">
                    {bScore.toFixed(3)}
                  </text>
                </>
              )}

              {/* Experiment 组 */}
              <text x={68} y={34} fill="var(--text-primary)" fontSize="10" fontWeight="600">
                实验: {e ? e.title.slice(0, 14) : "-"}
              </text>
              <rect
                x={210}
                y={25}
                width={200}
                height={12}
                rx={3}
                fill="var(--chart-grid)"
                opacity={0.45}
              />
              {e && (
                <>
                  <rect
                    x={210}
                    y={25}
                    width={Math.max(4, e.vec_score * 100)}
                    height={12}
                    rx={2}
                    fill="var(--chart-vec)"
                  />
                  <rect
                    x={210 + e.vec_score * 100}
                    y={25}
                    width={Math.max(0, e.bm25_score * 100)}
                    height={12}
                    rx={2}
                    fill="var(--chart-bm25)"
                  />
                  <circle
                    cx={210 + Math.min(198, eScore * 200)}
                    cy={31}
                    r={4}
                    fill="var(--chart-rrf)"
                  />
                  <text x={418} y={34} fill="var(--chart-rrf)" fontSize="10" fontWeight="700" fontFamily="monospace">
                    {eScore.toFixed(3)}
                  </text>
                </>
              )}

              <line x1={0} y1={48} x2={720} y2={48} stroke="var(--chart-grid)" strokeDasharray="3 3" />
            </g>
          );
        })}
      </svg>
    </div>
  );
}

/**
 * 原生 SVG 2：同心圆语义余弦靶图（Polar Cosine Orbit — Zero Mock）
 * 严格按真实 distance = 1 - similarity_to_query 计算半径，节点按 chunk_id 均匀铺展在极坐标环上。
 */
export function CosineOrbitSvg({ data }: { data: LabDlIntuitionResponse }) {
  const cx = 180;
  const cy = 160;
  const maxR = 128;
  const pts = data.chunk_points;

  return (
    <div className="flex flex-col items-center gap-2">
      <svg viewBox="0 0 360 320" className="w-full max-w-[360px]" role="img" aria-label="Embedding 余弦相似度同心靶图">
        {[0.25, 0.5, 0.75, 1.0].map((ring) => (
          <g key={ring}>
            <circle
              cx={cx}
              cy={cy}
              r={maxR * ring}
              fill="none"
              stroke="var(--chart-grid)"
              strokeDasharray="4 4"
            />
            <text
              x={cx + 4}
              y={cy - maxR * ring + 10}
              fill="var(--text-muted)"
              fontSize="9"
              fontFamily="monospace"
            >
              sim={(1 - ring).toFixed(2)}
            </text>
          </g>
        ))}

        {/* Query 中心核心 */}
        <circle cx={cx} cy={cy} r={14} fill="var(--chart-rrf)" />
        <text x={cx} y={cy + 3} textAnchor="middle" fill="#ffffff" fontSize="9" fontWeight="700">
          Query
        </text>

        {pts.map((pt, idx) => {
          const angle = (idx / Math.max(1, pts.length)) * Math.PI * 2 - Math.PI / 2;
          const dist = Math.max(0.14, Math.min(0.98, 1 - pt.similarity_to_query));
          const x = cx + Math.cos(angle) * maxR * dist;
          const y = cy + Math.sin(angle) * maxR * dist;
          const isPub = pt.visibility_scope === "PUBLIC_GROUP";
          const radius = Math.max(6, Math.min(14, 5 + pt.token_count / 60));
          return (
            <g key={pt.chunk_id}>
              <line
                x1={cx}
                y1={cy}
                x2={x}
                y2={y}
                stroke={isPub ? "var(--track-public-border)" : "var(--track-private-border)"}
                strokeWidth={1.5}
                className="dfy-flow-edge"
              />
              <circle
                cx={x}
                cy={y}
                r={radius}
                fill={isPub ? "var(--chart-bm25)" : "var(--chart-vec)"}
                stroke="#ffffff"
                strokeWidth={1.5}
              >
                <title>
                  {`${pt.title} (sim=${pt.similarity_to_query.toFixed(4)}, ${pt.token_count}T)\n${pt.preview}`}
                </title>
              </circle>
              <text
                x={x}
                y={y + radius + 11}
                textAnchor="middle"
                fill="var(--chart-axis)"
                fontSize="9"
                fontFamily="monospace"
              >
                #{pt.chunk_id} ({pt.similarity_to_query.toFixed(2)})
              </text>
            </g>
          );
        })}
      </svg>
      <div className="flex flex-wrap justify-center gap-3 text-[11px] text-slate-500">
        <span>越靠近中心 Query = 余弦相似度越高</span>
        <span>·</span>
        <span>青绿=公开切片 · 紫=私密切片</span>
      </div>
    </div>
  );
}

/**
 * 原生 SVG 3：Attention U 型上下文注意力衰减 + L0 800T 守卫直观图
 */
export function AttentionUCurveSvg({
  l0Cap,
  sampleTokens,
  lostWarning,
}: {
  l0Cap: number;
  sampleTokens: number;
  lostWarning: boolean;
}) {
  return (
    <div className="space-y-2">
      <svg viewBox="0 0 420 150" className="w-full" role="img" aria-label="长上下文 U 型注意力分布曲线">
        <line x1={30} y1={120} x2={400} y2={120} stroke="var(--chart-grid)" strokeWidth={1.5} />
        <line x1={30} y1={20} x2={30} y2={120} stroke="var(--chart-grid)" strokeWidth={1.5} />

        {/* 中部易遗忘区高亮带 */}
        <rect x={140} y={24} width={150} height={95} fill="var(--chart-rrf)" opacity={0.12} rx={4} />
        <text x={215} y={40} textAnchor="middle" fill="var(--chart-rrf)" fontSize="10" fontWeight="600">
          Lost in the Middle 注意力低谷区
        </text>

        {/* U 型注意力贝塞尔曲线 */}
        <path
          d="M 42 30 Q 120 112, 215 108 T 388 34"
          fill="none"
          stroke="var(--chart-vec)"
          strokeWidth={3}
        />

        <circle cx={42} cy={30} r={5} fill="var(--chart-bm25)" />
        <text x={46} y={22} fill="var(--chart-axis)" fontSize="9.5" fontWeight="600">
          L0 核心底线 (≤{l0Cap}T) + 高相关证据 Top1
        </text>

        <circle cx={388} cy={34} r={5} fill="var(--chart-bm25)" />
        <text x={384} y={22} textAnchor="end" fill="var(--chart-axis)" fontSize="9.5" fontWeight="600">
          当前提问 Query
        </text>
      </svg>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <span className="font-mono">
          当前采样证据：{sampleTokens} Tokens（L0 守卫上限：{l0Cap} Tokens）
        </span>
        <span
          className={`rounded px-2 py-0.5 font-medium ${
            lostWarning ? "bg-amber-100 text-amber-800" : "bg-emerald-100 text-emerald-800"
          }`}
        >
          {lostWarning ? "偏长提示：建议压缩 Top-K 防中间遗忘" : "注意力占位健康"}
        </span>
      </div>
    </div>
  );
}
