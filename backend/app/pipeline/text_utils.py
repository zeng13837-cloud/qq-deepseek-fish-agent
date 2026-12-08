"""中文 jieba 分词、FTS5 查询安全转义与时间统一工具函数（严格 0-Token）。"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jieba

_CST = timedelta(hours=8)
_TOKEN_KEEP_RE = re.compile(r"[\w\u4e00-\u9fff]+", re.UNICODE)


class TokenEstimator:
    """本地 Token 估算器：优先复用已缓存 tiktoken，离线无缓存时无缝退化为字符启发式估算（0-HTTP/0-LLM）。"""

    def __init__(self, allow_tiktoken_cache: bool = True) -> None:
        self._encoding: Any = None
        if allow_tiktoken_cache and self._has_local_tiktoken_cache():
            try:
                import tiktoken

                self._encoding = tiktoken.get_encoding("cl100k_base")
            except (ImportError, OSError, ValueError):
                self._encoding = None

    @staticmethod
    def _has_local_tiktoken_cache() -> bool:
        cache_dirs = [
            os.environ.get("TIKTOKEN_CACHE_DIR", ""),
            str(Path.home() / ".cache" / "tiktoken"),
            "/tmp/data-gym-cache",
        ]
        for raw_dir in cache_dirs:
            if raw_dir and Path(raw_dir).exists() and any(Path(raw_dir).iterdir()):
                return True
        return False

    def count_text(self, text_val: str) -> int:
        if not text_val:
            return 0
        if self._encoding is not None:
            return len(self._encoding.encode(text_val))
        cjk_count = sum(1 for ch in text_val if "\u4e00" <= ch <= "\u9fff")
        other_count = len(text_val) - cjk_count
        return max(1, math.ceil(cjk_count * 1.5 + other_count / 3.8))

    def count_messages(self, messages: Sequence[dict[str, Any]]) -> int:
        """估算多模态对话消息输入 Token（避免将 base64 图片直接送入 tiktoken）。"""
        total = 4
        for msg in messages:
            content = msg.get("content", "")
            if isinstance(content, str):
                total += self.count_text(content) + 4
            elif isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    part_type = part.get("type")
                    if part_type == "text":
                        total += self.count_text(str(part.get("text", "")))
                    elif part_type == "image_url":
                        total += 1024
                total += 4
        return total


def now_cst() -> datetime:
    """获取当前北京时间（UTC+8）。"""
    return datetime.now(UTC) + _CST


def now_cst_iso() -> str:
    """获取当前北京时间 ISO-8601 字符串（精确到毫秒）。"""
    return now_cst().isoformat(timespec="milliseconds")


def cst_plus_days_iso(days: int) -> str:
    """返回当前北京时间偏移 N 天后的 ISO-8601 字符串（如 30 天回收站过期时间）。"""
    return (now_cst() + timedelta(days=days)).isoformat(timespec="milliseconds")


def tokenize_for_fts(text_val: str) -> str:
    """使用 jieba 搜索引擎模式切分并清理纯标点，生成 FTS5 索引文本。"""
    if not text_val or not text_val.strip():
        return ""
    tokens: list[str] = []
    for raw_tok in jieba.cut_for_search(text_val):
        cleaned = raw_tok.strip()
        if not cleaned:
            continue
        if _TOKEN_KEEP_RE.search(cleaned):
            tokens.append(cleaned)
    return " ".join(tokens)


def extract_query_terms(query_text: str) -> list[str]:
    """抽取去重后的中文/英文检索词项列表，用于 BM25 与白盒命中解释。"""
    if not query_text or not query_text.strip():
        return []
    seen: set[str] = set()
    terms: list[str] = []
    for raw_tok in jieba.cut_for_search(query_text):
        tok = raw_tok.strip()
        if not tok or not _TOKEN_KEEP_RE.search(tok):
            continue
        lowered = tok.lower()
        if lowered not in seen:
            seen.add(lowered)
            terms.append(tok)
    return terms


def build_fts5_match_query(query_text: str) -> tuple[str, list[str]]:
    """安全构造 FTS5 MATCH 查询串：引号转义并 OR 连接，彻底免疫 C++/NOT/* 等语法崩溃。"""
    terms = extract_query_terms(query_text)
    if not terms:
        return "", []
    escaped = ['"' + term.replace('"', '""') + '"' for term in terms[:24]]
    return " OR ".join(escaped), terms


def distance_to_similarity(distance: float) -> float:
    """将 sqlite-vec 距离转为 (0, 1] 区间单调递增相似度得分。"""
    return round(1.0 / (1.0 + max(0.0, float(distance))), 6)


def bm25_to_similarity(raw_bm25: float) -> float:
    """将 SQLite FTS5 负值 bm25() 排名转为 [0, 1) 单调递增相关性得分。"""
    abs_rank = max(0.0, -float(raw_bm25))
    return round(abs_rank / (1.0 + abs_rank), 6)


_MACRO_QUERY_RE = re.compile(
    r"(?:综述|总结|汇总|全貌|概览|整体|脉络|演进|演变|进展|主要共识|核心结论|梳理一下|复盘|总体情况|全景|阶段小结)"
)


def is_macro_overview_query(query: str) -> bool:
    """0-Token 识别宏观综述类提问，驱动层次化 RAG 优先加权 TOPIC_DIGEST 专题摘要层。"""
    cleaned = query.strip()
    if not cleaned:
        return False
    return bool(_MACRO_QUERY_RE.search(cleaned))


def dir_size_bytes(root: Path) -> int:
    """安全统计目录及其子目录下文件总字节数（0-Token）。"""
    if not root.exists():
        return 0
    total = 0
    for p in root.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def phase_relation_for(
    doc_phase: str,
    active_phase: str,
    inherited_phases: Sequence[str],
) -> str:
    """判定文档所属时期与当前活跃时期的关系（CURRENT / INHERITED / OTHER）。"""
    cleaned = str(doc_phase or "INCUBATION").strip() or "INCUBATION"
    if cleaned == active_phase:
        return "CURRENT"
    if cleaned in set(inherited_phases):
        return "INHERITED"
    return "OTHER"

