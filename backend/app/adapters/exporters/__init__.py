"""外部知识库单向导出适配器包（遵守插件化 ExportAdapter 契约）。"""

from app.adapters.exporters.base import (
    ExportAdapter,
    ExportDocumentPayload,
    ExportRegistry,
    ExportResult,
)
from app.adapters.exporters.feishu_wiki import FeishuWikiAdapter, FeishuWikiSyncService
from app.adapters.exporters.local_md import LocalMarkdownAdapter

__all__ = [
    "ExportAdapter",
    "ExportDocumentPayload",
    "ExportRegistry",
    "ExportResult",
    "FeishuWikiAdapter",
    "FeishuWikiSyncService",
    "LocalMarkdownAdapter",
]
