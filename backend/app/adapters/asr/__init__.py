"""Phase 16 可插拔双路线语音 ASR 适配器包。"""

from app.adapters.asr.backends import CloudAsrBackend, LocalAsrBackend, PluggableAsrRouter
from app.adapters.asr.base import AsrBackendProtocol, AsrTranscriptResult

__all__ = [
    "AsrBackendProtocol",
    "AsrTranscriptResult",
    "CloudAsrBackend",
    "LocalAsrBackend",
    "PluggableAsrRouter",
]
