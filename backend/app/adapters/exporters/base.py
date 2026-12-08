"""外部知识资产单向导出适配器抽象契约与注册表（解耦飞书/Notion/Obsidian/本地 Markdown）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.db.vectors import VisibilityScope


@dataclass(frozen=True)
class ExportDocumentPayload:
    """传递给外部导出适配器的标准化文档载体（严禁携带私密草稿或敏感凭据）。"""

    doc_id: str
    visibility_scope: VisibilityScope
    doc_kind: str
    title: str
    content_md: str
    topic_name: str
    tags: list[str]
    maturity_status: str
    proposer_name: str
    source_raw_msg_ids: list[str]
    source_att_ids: list[str]
    dynamic_metadata: dict[str, Any]
    sync_external_enabled: bool
    phase: str
    status: str
    created_at: str
    updated_at: str
    parent_doc_id: str | None = None


@dataclass(frozen=True)
class ExportResult:
    """外部导出执行结果。"""

    doc_id: str
    adapter_name: str
    visibility_scope: VisibilityScope
    sync_status: str  # SYNCED | PENDING | DELETED | SKIPPED | FAILED
    external_space_id: str
    external_node_id: str
    exported_assets: list[str] = field(default_factory=list)
    content_hash: str = ""
    error: str | None = None


@runtime_checkable
class ExportAdapter(Protocol):
    """统一外部导出适配器接口，保障新增飞书/Notion/Obsidian 零入侵核心逻辑。"""

    adapter_name: str

    def export_document(self, payload: ExportDocumentPayload) -> ExportResult: ...

    def delete_document(
        self,
        doc_id: str,
        visibility_scope: VisibilityScope,
        external_node_id: str = "",
    ) -> bool: ...

    def health_check(self) -> dict[str, Any]: ...


class ExportRegistry:
    """管理所有已启用的外部单向导出适配器。"""

    def __init__(self) -> None:
        self._adapters: dict[str, ExportAdapter] = {}

    def register(self, adapter: ExportAdapter) -> None:
        if not isinstance(adapter, ExportAdapter):
            raise TypeError(f"适配器 {adapter!r} 未实现 ExportAdapter 契约")
        self._adapters[adapter.adapter_name] = adapter

    def get(self, name: str) -> ExportAdapter:
        if name not in self._adapters:
            raise KeyError(f"未注册导出适配器: {name}")
        return self._adapters[name]

    def list_names(self) -> list[str]:
        return list(self._adapters.keys())

    def all_adapters(self) -> list[ExportAdapter]:
        return list(self._adapters.values())
