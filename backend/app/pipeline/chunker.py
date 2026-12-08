"""教学型可插拔切片器与纯计算 A/B 试切对比模块（严格 0-Token，严禁 import LLM/HTTP）。"""

from __future__ import annotations

import re
from typing import Any

from app.pipeline.contracts import (
    ChunkABComparison,
    ChunkConfig,
    ChunkerProtocol,
    ChunkPiece,
    ChunkPresetMeta,
    ChunkStats,
)
from app.pipeline.text_utils import TokenEstimator, tokenize_for_fts

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？.!?\n])\s*")

_PARAM_EXPLANATIONS: dict[str, str] = {
    "target_tokens": "每块切片的目标长度。较小更精准但缺少上下文；较大语义更完整但单次喂给模型的成本略高。",
    "overlap_tokens": "相邻两块之间重复保留的重叠字词量。适当重叠可以防止关键句子正好在切分边界处被腰斩。",
    "min_chunk_tokens": "合并碎片的下限阈值。过短的末尾残片会自动并入上一块，避免检索出没有信息量的碎片。",
}

_PRESETS: dict[str, ChunkPresetMeta] = {
    "short_insight": ChunkPresetMeta(
        strategy_id="short_insight",
        label="短灵感碎片模式",
        description="适合群聊火花、私聊闪念与短条目，每块聚焦单个观点。",
        teaching_tip="群聊想法通常篇幅较短且话题切换快，推荐 220 Tokens 左右切分，命中精准不易混入无关闲聊。",
        config=ChunkConfig(
            strategy_id="short_insight",
            version="v1",
            target_tokens=220,
            overlap_tokens=40,
            min_chunk_tokens=30,
        ),
        param_explanations=_PARAM_EXPLANATIONS,
    ),
    "default_paragraph": ChunkPresetMeta(
        strategy_id="default_paragraph",
        label="通用段落均衡模式",
        description="默认均衡策略，兼顾日常聊天整理与中等篇幅文章。",
        teaching_tip="优先按 Markdown 标题和空行段落自然切分，保持 450 Tokens 与 80 Tokens 重叠，适合绝大多数场景。",
        config=ChunkConfig(
            strategy_id="default_paragraph",
            version="v1",
            target_tokens=450,
            overlap_tokens=80,
            min_chunk_tokens=40,
        ),
        param_explanations=_PARAM_EXPLANATIONS,
    ),
    "long_document": ChunkPresetMeta(
        strategy_id="long_document",
        label="长文档深度模式",
        description="适合 PDF 研报、Word 方案与长篇网页正文，保留完整论证链。",
        teaching_tip="长文档依赖上下文逻辑推演，800 Tokens 配合 120 Tokens 重叠能完整保住图表说明与结论段落。",
        config=ChunkConfig(
            strategy_id="long_document",
            version="v1",
            target_tokens=800,
            overlap_tokens=120,
            min_chunk_tokens=60,
        ),
        param_explanations=_PARAM_EXPLANATIONS,
    ),
}


class TeachingChunker(ChunkerProtocol):
    """基于标题/段落/句子边界的教学型可插拔切片器（支持纯计算 A/B 对比）。"""

    def __init__(self, estimator: TokenEstimator | None = None) -> None:
        self._estimator = estimator or TokenEstimator()

    def list_presets(self) -> list[ChunkPresetMeta]:
        """返回面向教学型 UI 的切片场景预设列表。"""
        return list(_PRESETS.values())

    def resolve_config(
        self, strategy_id: str | None = None, **overrides: Any
    ) -> ChunkConfig:
        """解析策略预设并安全应用参数覆盖（防止 overlap >= target 死循环）。"""
        key = (strategy_id or "default_paragraph").strip()
        base = _PRESETS[key].config if key in _PRESETS else _PRESETS["default_paragraph"].config
        target = max(40, int(overrides.get("target_tokens") or base.target_tokens))
        raw_overlap = overrides.get("overlap_tokens")
        overlap = int(raw_overlap) if raw_overlap is not None else base.overlap_tokens
        overlap = max(0, min(overlap, target - 1))
        min_tok = max(1, min(int(overrides.get("min_chunk_tokens") or base.min_chunk_tokens), target))
        version = str(overrides.get("version") or base.version).strip() or "v1"
        return ChunkConfig(
            strategy_id=key,
            version=version,
            target_tokens=target,
            overlap_tokens=overlap,
            min_chunk_tokens=min_tok,
        )

    def chunk(self, text_body: str, config: ChunkConfig | None = None) -> list[ChunkPiece]:
        """按 Markdown 标题、段落与句界安全切分文本并生成 jieba 分词视图。"""
        normalized = text_body.replace("\r\n", "\n").strip()
        if not normalized:
            return []

        cfg = self.resolve_config(
            config.strategy_id if config else None,
            target_tokens=config.target_tokens if config else None,
            overlap_tokens=config.overlap_tokens if config else None,
            min_chunk_tokens=config.min_chunk_tokens if config else None,
            version=config.version if config else None,
        )

        segments = self._split_into_atomic_segments(normalized, cfg.target_tokens)
        grouped = self._pack_segments_with_overlap(segments, cfg)

        pieces: list[ChunkPiece] = []
        cursor = 0
        for idx, (chunk_text, heading_path) in enumerate(grouped):
            found_idx = normalized.find(chunk_text[: min(48, len(chunk_text))], max(0, cursor - 200))
            char_start = found_idx if found_idx >= 0 else cursor
            char_end = min(len(normalized), char_start + len(chunk_text))
            cursor = max(cursor, char_start)
            pieces.append(
                ChunkPiece(
                    chunk_index=idx,
                    content=chunk_text,
                    tokenized_content=tokenize_for_fts(chunk_text),
                    token_count=self._estimator.count_text(chunk_text),
                    char_start=char_start,
                    char_end=char_end,
                    heading_path=heading_path,
                )
            )
        return pieces

    def _split_into_atomic_segments(
        self, text_body: str, target_tokens: int
    ) -> list[tuple[str, str]]:
        heading_stack: list[tuple[int, str]] = []
        paragraphs = [p.strip() for p in re.split(r"\n{2,}", text_body) if p.strip()]
        units: list[tuple[str, str]] = []

        for para in paragraphs:
            first_line = para.splitlines()[0].strip()
            heading_match = _HEADING_RE.match(first_line)
            if heading_match:
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                heading_stack = [h for h in heading_stack if h[0] < level]
                heading_stack.append((level, title))

            heading_path = " > ".join(h[1] for h in heading_stack)
            if self._estimator.count_text(para) <= target_tokens:
                units.append((para, heading_path))
                continue

            for sent in _SENTENCE_SPLIT_RE.split(para):
                sent_clean = sent.strip()
                if not sent_clean:
                    continue
                if self._estimator.count_text(sent_clean) <= target_tokens:
                    units.append((sent_clean, heading_path))
                else:
                    for piece in self._hard_slice_by_tokens(sent_clean, target_tokens):
                        units.append((piece, heading_path))
        return units

    def _hard_slice_by_tokens(self, text_val: str, target_tokens: int) -> list[str]:
        """对超长无标点行按安全字符窗口切分，保证严格前进而绝不死循环。"""
        approx_chars = max(24, int(target_tokens * 1.4))
        slices: list[str] = []
        pos = 0
        total = len(text_val)
        while pos < total:
            end = min(total, pos + approx_chars)
            while end > pos + 8 and self._estimator.count_text(text_val[pos:end]) > target_tokens:
                end -= max(4, (end - pos) // 4)
            part = text_val[pos:end].strip()
            if part:
                slices.append(part)
            pos = end
        return slices

    def _pack_segments_with_overlap(
        self, segments: list[tuple[str, str]], cfg: ChunkConfig
    ) -> list[tuple[str, str]]:
        chunks: list[tuple[str, str]] = []
        buf: list[tuple[str, str]] = []
        buf_tokens = 0

        for seg_text, heading in segments:
            seg_tokens = self._estimator.count_text(seg_text)
            if buf and (buf_tokens + seg_tokens) > cfg.target_tokens:
                joined = "\n\n".join(s[0] for s in buf)
                chunks.append((joined, buf[0][1]))
                buf, buf_tokens = self._select_overlap_tail(buf, cfg.overlap_tokens)

            buf.append((seg_text, heading))
            buf_tokens += seg_tokens

        if buf:
            tail_text = "\n\n".join(s[0] for s in buf)
            if chunks and self._estimator.count_text(tail_text) < cfg.min_chunk_tokens:
                prev_text, prev_heading = chunks[-1]
                combined = f"{prev_text}\n\n{tail_text}"
                if self._estimator.count_text(combined) <= int(cfg.target_tokens * 1.35):
                    chunks[-1] = (combined, prev_heading)
                else:
                    chunks.append((tail_text, buf[0][1]))
            else:
                chunks.append((tail_text, buf[0][1]))
        return chunks

    def _select_overlap_tail(
        self, buf: list[tuple[str, str]], overlap_tokens: int
    ) -> tuple[list[tuple[str, str]], int]:
        if overlap_tokens <= 0 or not buf:
            return [], 0
        kept: list[tuple[str, str]] = []
        acc = 0
        for seg_text, heading in reversed(buf):
            tok = self._estimator.count_text(seg_text)
            if kept and (acc + tok) > overlap_tokens:
                break
            if not kept and tok > overlap_tokens:
                tail_chars = max(12, int(overlap_tokens * 1.2))
                snippet = seg_text[-tail_chars:].strip()
                if snippet:
                    kept.append((snippet, heading))
                    acc += self._estimator.count_text(snippet)
                break
            kept.append((seg_text, heading))
            acc += tok
        kept.reverse()
        return kept, acc

    def compare_ab(
        self, text_body: str, config_a: ChunkConfig, config_b: ChunkConfig
    ) -> ChunkABComparison:
        """纯计算 A/B 试切对比（0 写库、0 Token 消耗）。"""
        cfg_a = self.resolve_config(
            config_a.strategy_id,
            target_tokens=config_a.target_tokens,
            overlap_tokens=config_a.overlap_tokens,
            min_chunk_tokens=config_a.min_chunk_tokens,
            version=config_a.version,
        )
        cfg_b = self.resolve_config(
            config_b.strategy_id,
            target_tokens=config_b.target_tokens,
            overlap_tokens=config_b.overlap_tokens,
            min_chunk_tokens=config_b.min_chunk_tokens,
            version=config_b.version,
        )
        chunks_a = self.chunk(text_body, cfg_a)
        chunks_b = self.chunk(text_body, cfg_b)
        return ChunkABComparison(
            strategy_a=cfg_a,
            strategy_b=cfg_b,
            chunks_a=chunks_a,
            chunks_b=chunks_b,
            stats_a=self._compute_stats(chunks_a, cfg_a),
            stats_b=self._compute_stats(chunks_b, cfg_b),
        )

    @staticmethod
    def _compute_stats(pieces: list[ChunkPiece], cfg: ChunkConfig) -> ChunkStats:
        if not pieces:
            return ChunkStats(0, 0, 0.0, 0, 0, 0.0)
        counts = [p.token_count for p in pieces]
        total = sum(counts)
        ratio = round(cfg.overlap_tokens / max(1, cfg.target_tokens), 3)
        return ChunkStats(
            chunk_count=len(pieces),
            total_tokens=total,
            avg_tokens=round(total / len(pieces), 2),
            max_tokens=max(counts),
            min_tokens=min(counts),
            overlap_ratio=ratio,
        )
