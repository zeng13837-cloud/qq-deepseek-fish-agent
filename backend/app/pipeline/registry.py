"""五段管线组件注册表（遵守代码铁律 #5：路由层仅按抽象名称装配，禁止硬编码实现）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.pipeline.contracts import (
    ChunkerProtocol,
    CleanerProtocol,
    EmbedderProtocol,
    ParserProtocol,
    PlatformExtractorProtocol,
    RerankerProtocol,
    RetrieverProtocol,
)


@dataclass
class PipelineRegistry:
    """管理 Parser/Cleaner/Chunker/Embedder/Reranker/Retriever 与平台解析插件的可替换注册中心。"""

    parsers: dict[str, ParserProtocol] = field(default_factory=dict)
    cleaners: dict[str, CleanerProtocol] = field(default_factory=dict)
    chunkers: dict[str, ChunkerProtocol] = field(default_factory=dict)
    embedders: dict[str, EmbedderProtocol] = field(default_factory=dict)
    rerankers: dict[str, RerankerProtocol] = field(default_factory=dict)
    public_retrievers: dict[str, RetrieverProtocol] = field(default_factory=dict)
    debug_retrievers: dict[str, RetrieverProtocol] = field(default_factory=dict)
    platform_extractors: dict[str, PlatformExtractorProtocol] = field(default_factory=dict)

    default_parser: str = "default"
    default_cleaner: str = "default"
    default_chunker: str = "default"
    default_embedder: str = "default"
    default_reranker: str = "noop"
    default_public_retriever: str = "public"
    default_debug_retriever: str = "debug"

    def register_parser(self, name: str, impl: ParserProtocol, *, as_default: bool = False) -> None:
        if not isinstance(impl, ParserProtocol):
            raise TypeError(f"组件 {name} 未实现 ParserProtocol")
        self.parsers[name] = impl
        if as_default or name == self.default_parser:
            self.default_parser = name

    def register_cleaner(
        self, name: str, impl: CleanerProtocol, *, as_default: bool = False
    ) -> None:
        if not isinstance(impl, CleanerProtocol):
            raise TypeError(f"组件 {name} 未实现 CleanerProtocol")
        self.cleaners[name] = impl
        if as_default or name == self.default_cleaner:
            self.default_cleaner = name

    def register_chunker(
        self, name: str, impl: ChunkerProtocol, *, as_default: bool = False
    ) -> None:
        if not isinstance(impl, ChunkerProtocol):
            raise TypeError(f"组件 {name} 未实现 ChunkerProtocol")
        self.chunkers[name] = impl
        if as_default or name == self.default_chunker:
            self.default_chunker = name

    def register_embedder(
        self, name: str, impl: EmbedderProtocol, *, as_default: bool = False
    ) -> None:
        if not isinstance(impl, EmbedderProtocol):
            raise TypeError(f"组件 {name} 未实现 EmbedderProtocol")
        self.embedders[name] = impl
        if as_default or name == self.default_embedder:
            self.default_embedder = name

    def register_reranker(
        self, name: str, impl: RerankerProtocol, *, as_default: bool = False
    ) -> None:
        if not isinstance(impl, RerankerProtocol):
            raise TypeError(f"组件 {name} 未实现 RerankerProtocol")
        self.rerankers[name] = impl
        if as_default or name == self.default_reranker:
            self.default_reranker = name

    def register_public_retriever(
        self, name: str, impl: RetrieverProtocol, *, as_default: bool = False
    ) -> None:
        if not isinstance(impl, RetrieverProtocol):
            raise TypeError(f"组件 {name} 未实现 RetrieverProtocol")
        self.public_retrievers[name] = impl
        if as_default or name == self.default_public_retriever:
            self.default_public_retriever = name

    def register_debug_retriever(
        self, name: str, impl: RetrieverProtocol, *, as_default: bool = False
    ) -> None:
        if not isinstance(impl, RetrieverProtocol):
            raise TypeError(f"组件 {name} 未实现 RetrieverProtocol")
        self.debug_retrievers[name] = impl
        if as_default or name == self.default_debug_retriever:
            self.default_debug_retriever = name

    def register_platform_extractor(
        self, impl: PlatformExtractorProtocol, *, name: str | None = None
    ) -> None:
        if not isinstance(impl, PlatformExtractorProtocol):
            raise TypeError(f"平台解析插件 {name or impl!r} 未实现 PlatformExtractorProtocol")
        key = name or impl.platform_code
        self.platform_extractors[key] = impl

    def resolve_platform_extractor(self, url: str) -> PlatformExtractorProtocol | None:
        for key, impl in self.platform_extractors.items():
            if key == "generic":
                continue
            if impl.matches(url):
                return impl
        return self.platform_extractors.get("generic")

    def get_parser(self, name: str | None = None) -> ParserProtocol:
        key = name or self.default_parser
        if key not in self.parsers:
            raise KeyError(f"未注册的 Parser: {key}")
        return self.parsers[key]

    def get_cleaner(self, name: str | None = None) -> CleanerProtocol:
        key = name or self.default_cleaner
        if key not in self.cleaners:
            raise KeyError(f"未注册的 Cleaner: {key}")
        return self.cleaners[key]

    def get_chunker(self, name: str | None = None) -> ChunkerProtocol:
        key = name or self.default_chunker
        if key not in self.chunkers:
            raise KeyError(f"未注册的 Chunker: {key}")
        return self.chunkers[key]

    def get_embedder(self, name: str | None = None) -> EmbedderProtocol:
        key = name or self.default_embedder
        if key not in self.embedders:
            raise KeyError(f"未注册的 Embedder: {key}")
        return self.embedders[key]

    def get_reranker(self, name: str | None = None) -> RerankerProtocol:
        key = name or self.default_reranker
        if key not in self.rerankers:
            raise KeyError(f"未注册的 Reranker: {key}")
        return self.rerankers[key]

    def get_public_retriever(self, name: str | None = None) -> RetrieverProtocol:
        key = name or self.default_public_retriever
        if key not in self.public_retrievers:
            raise KeyError(f"未注册的 PublicRetriever: {key}")
        return self.public_retrievers[key]

    def get_debug_retriever(self, name: str | None = None) -> RetrieverProtocol:
        key = name or self.default_debug_retriever
        if key not in self.debug_retrievers:
            raise KeyError(f"未注册的 DebugRetriever: {key}")
        return self.debug_retrievers[key]

    def describe(self) -> dict[str, Any]:
        """返回当前注册表已装配组件的只读白盒清单。"""
        return {
            "parsers": list(self.parsers.keys()),
            "cleaners": list(self.cleaners.keys()),
            "chunkers": list(self.chunkers.keys()),
            "embedders": list(self.embedders.keys()),
            "rerankers": list(self.rerankers.keys()),
            "public_retrievers": list(self.public_retrievers.keys()),
            "debug_retrievers": list(self.debug_retrievers.keys()),
            "platform_extractors": list(self.platform_extractors.keys()),
            "defaults": {
                "parser": self.default_parser,
                "cleaner": self.default_cleaner,
                "chunker": self.default_chunker,
                "embedder": self.default_embedder,
                "reranker": self.default_reranker,
                "public_retriever": self.default_public_retriever,
                "debug_retriever": self.default_debug_retriever,
            },
        }
