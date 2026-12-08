"""Phase 3 五段解耦管线抽象契约、标准 DTO 与领域异常（遵守代码铁律 #5）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from app.db.vectors import VisibilityScope

SearchScope = Literal["PUBLIC_ONLY", "PRIVATE_ONLY", "ALL"]


class PipelineError(RuntimeError):
    """数据处理管线基础异常。"""


class ApprovalRequiredError(PipelineError):
    """未经过人工确认（approved=True）即试图执行耗费 Token 解析时抛出。"""


class AntiCrawlError(PipelineError):
    """网页抓取遭遇反爬、挑战页或有效正文过少时抛出，引导手工补录。"""


class UnsafeUrlError(PipelineError):
    """URL 触发 SSRF 安全拦截（内网/环回/保留地址或非法协议）时抛出。"""


class UnsupportedFormatError(PipelineError):
    """遇到尚未支持的旧版二进制或音视频格式时抛出。"""


class EmbeddingDimensionMismatchError(PipelineError):
    """当前活跃向量库维度或模型与写入请求不匹配时阻断并指引影子重索引。"""


class ReindexAlreadyRunningError(PipelineError):
    """同一作用域已有进行中的影子重索引任务时阻断并发重入。"""


class IsolationViolationError(PipelineError):
    """违背双库物理隔离或跨密级禁止操作规则（如直接升格 PRIVATE_NOTE）时抛出。"""


class ConcurrencyConflictError(PipelineError):
    """乐观锁校验失败（文档已在其他会话或标签页更新）时抛出。"""

    def __init__(self, doc_id: str, expected_updated_at: str, latest_updated_at: str) -> None:
        super().__init__(
            f"文档 {doc_id} 已被其他操作更新（期望 {expected_updated_at}，最新 {latest_updated_at}）"
        )
        self.doc_id = doc_id
        self.expected_updated_at = expected_updated_at
        self.latest_updated_at = latest_updated_at


@dataclass(frozen=True)
class ParseEstimate:
    """附件解析前 0-Token CPU 费用与扫描件预估结果。"""

    att_id: str
    can_parse: bool
    parser_kind: str
    is_scanned_pdf: bool
    scanned_page_ratio: float
    page_count: int
    requires_vlm: bool
    requires_download: bool
    estimated_tokens: int
    estimated_cost_cny: float
    warning: str = ""
    is_long_screenshot: bool = False
    segment_count: int = 1
    image_width: int = 0
    image_height: int = 0
    platform: str = ""
    host_memory_warning: str = ""
    estimated_duration_sec: float = 0.0
    asr_route: str = ""


@dataclass(frozen=True)
class PlatformExtractResult:
    """六大外部平台插件化分级抽取结构化输出。"""

    platform: str
    platform_label: str
    title: str
    content_md: str
    author: str = ""
    published_at: str = ""
    cover_url: str = ""
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParseOutput:
    """附件或网页解析执行结果。"""

    att_id: str
    parse_status: str
    extracted_text_md: str
    metadata: dict[str, Any] = field(default_factory=dict)
    billing: dict[str, Any] | None = None
    error: str | None = None


@dataclass(frozen=True)
class ScreenOutput:
    """关注雷达引导的纯文字批处理初筛结果。"""

    batch_id: str
    skipped: bool
    reason: str
    processed_count: int
    suggestions_by_msg_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    billing: dict[str, Any] | None = None


@dataclass(frozen=True)
class ChunkConfig:
    """可调切片参数配置。"""

    strategy_id: str = "default_paragraph"
    version: str = "v1"
    target_tokens: int = 450
    overlap_tokens: int = 80
    min_chunk_tokens: int = 40


@dataclass(frozen=True)
class ChunkPresetMeta:
    """教学型切片预设模板及人话解释气泡元数据。"""

    strategy_id: str
    label: str
    description: str
    teaching_tip: str
    config: ChunkConfig
    param_explanations: dict[str, str]


@dataclass(frozen=True)
class ChunkPiece:
    """单块文本切片结构。"""

    chunk_index: int
    content: str
    tokenized_content: str
    token_count: int
    char_start: int
    char_end: int
    heading_path: str = ""


@dataclass(frozen=True)
class ChunkStats:
    """切片统计指标，用于 A/B 试切对比。"""

    chunk_count: int
    total_tokens: int
    avg_tokens: float
    max_tokens: int
    min_tokens: int
    overlap_ratio: float


@dataclass(frozen=True)
class ChunkABComparison:
    """纯计算 A/B 试切对比预览结果。"""

    strategy_a: ChunkConfig
    strategy_b: ChunkConfig
    chunks_a: list[ChunkPiece]
    chunks_b: list[ChunkPiece]
    stats_a: ChunkStats
    stats_b: ChunkStats


@dataclass(frozen=True)
class EmbedIndexResult:
    """双物理向量库与 FTS5 写入结果。"""

    doc_id: str
    visibility_scope: VisibilityScope
    registry_id: str
    table_name: str
    embed_model_id: str
    embed_dim: int
    chunk_ids: list[int]
    billing: dict[str, Any] | None = None


@dataclass(frozen=True)
class RetrievalHit:
    """单条混合检索命中切片（含白盒得分与出处）。"""

    chunk_id: int
    doc_id: str
    visibility_scope: VisibilityScope
    scope_badge: str
    title: str
    content: str
    topic_name: str
    doc_kind: str
    vec_score: float
    bm25_score: float
    fused_score: float
    rerank_score: float | None = None
    matched_terms: list[str] = field(default_factory=list)
    source_raw_msg_ids: list[str] = field(default_factory=list)
    created_at: str = ""
    phase: str = "INCUBATION"
    phase_relation: Literal["CURRENT", "INHERITED", "OTHER"] = "CURRENT"


@dataclass(frozen=True)
class RetrievalResult:
    """混合检索输出及白盒调试元数据。"""

    query: str
    search_scope: str
    hits: list[RetrievalHit]
    assembled_context_preview: str
    debug_meta: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class PlatformExtractorProtocol(Protocol):
    """外部平台分级解析插件契约（禁止在路由层硬编码平台实现）。"""

    platform_code: str
    platform_label: str

    def matches(self, url: str) -> bool: ...

    def extract(self, url: str, html_text: str) -> PlatformExtractResult: ...


@runtime_checkable
class ParserProtocol(Protocol):
    """第 1 段契约：多模态附件与网页抓取解析器。"""

    def estimate(self, att_id: str) -> ParseEstimate: ...

    async def parse(
        self,
        att_id: str,
        *,
        approved: bool,
        max_vlm_pages: int = 10,
        force: bool = False,
    ) -> ParseOutput: ...

    def manual_paste(self, att_id: str, pasted_text_md: str) -> ParseOutput: ...


@runtime_checkable
class CleanerProtocol(Protocol):
    """第 2 段契约：关注雷达引导的纯文字批处理初筛器。"""

    async def screen_messages(
        self, raw_msg_ids: list[str], profile_id: str
    ) -> ScreenOutput: ...


@runtime_checkable
class ChunkerProtocol(Protocol):
    """第 3 段契约：教学型可插拔切片与 A/B 试切器。"""

    def list_presets(self) -> list[ChunkPresetMeta]: ...

    def resolve_config(
        self, strategy_id: str | None = None, **overrides: Any
    ) -> ChunkConfig: ...

    def chunk(self, text_body: str, config: ChunkConfig | None = None) -> list[ChunkPiece]: ...

    def compare_ab(
        self, text_body: str, config_a: ChunkConfig, config_b: ChunkConfig
    ) -> ChunkABComparison: ...


@runtime_checkable
class EmbedderProtocol(Protocol):
    """第 4 段契约：物理隔离双库向量化与 FTS5 同步索引器。"""

    async def index_chunks(
        self,
        doc_id: str,
        visibility_scope: VisibilityScope,
        pieces: list[ChunkPiece],
        *,
        agent_id: str,
        profile_id: str,
        group_id: str,
        project_id: str,
        phase: str,
        chunk_strategy_version: str,
        module_name: str = "EMBEDDING",
    ) -> EmbedIndexResult: ...

    async def embed_query(
        self,
        query_text: str,
        *,
        module_name: str = "QA_CREATION",
        group_id: str = "",
    ) -> tuple[list[float], str, int, dict[str, Any] | None]: ...


@runtime_checkable
class RerankerProtocol(Protocol):
    """第 5 段扩展插槽：检索重排器契约。"""

    async def rerank(
        self, query: str, hits: list[RetrievalHit], top_k: int
    ) -> list[RetrievalHit]: ...


@runtime_checkable
class RetrieverProtocol(Protocol):
    """第 5 段契约：向量 + BM25 混合检索器。"""

    async def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        vec_weight: float = 0.65,
        bm25_weight: float = 0.35,
        min_score: float = 0.0,
        **kwargs: Any,
    ) -> RetrievalResult: ...
