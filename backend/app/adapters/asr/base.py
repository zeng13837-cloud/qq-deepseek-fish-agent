"""Phase 16 可插拔双路线语音 ASR 契约、偏好管理与轻量 ffmpeg 预处理工具。"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from app.pipeline.text_utils import now_cst_iso

ASR_PREF_KEY = "_asr_prefs"
AsrRoutePreference = Literal["AUTO", "CLOUD", "LOCAL"]


@dataclass(frozen=True)
class AsrTranscriptResult:
    """语音转写统一返回 DTO。"""

    text: str
    backend_kind: Literal["cloud", "local"]
    engine_name: str
    duration_sec: float
    preprocessed_wav: bool
    preprocess_note: str = ""
    billing: dict[str, Any] | None = None


@runtime_checkable
class AsrBackendProtocol(Protocol):
    """可插拔 ASR 后端协议（云端 API 与宿主机本地语音服务通用）。"""

    backend_kind: Literal["cloud", "local"]

    def is_configured(self) -> bool:
        """返回当前后端是否已具备调用条件（0-Token）。"""

    async def transcribe_file(
        self,
        audio_path: Path,
        *,
        language: str = "zh",
        group_id: str = "",
        estimated_duration_sec: float = 0.0,
    ) -> AsrTranscriptResult:
        """执行音频转写并返回标准 DTO。"""

    async def probe_health(self) -> dict[str, Any]:
        """执行轻量只读健康探测。"""


def default_asr_prefs() -> dict[str, Any]:
    return {
        "preferred_route": "AUTO",  # AUTO | CLOUD | LOCAL
        "private_prefer_local": True,
        "private_strict_local": False,
        "cloud_model": "FunAudioLLM/SenseVoiceSmall",
        "cloud_price_per_minute_cny": 0.02,
        "ffmpeg_preprocess_enabled": True,
        "updated_at": now_cst_iso(),
    }


def estimate_audio_duration_sec(file_size_bytes: int, filename: str = "") -> float:
    """0-Token 基于文件体积与格式估算语音时长（秒），用于转写前透明估费。"""
    sz = max(0, int(file_size_bytes or 0))
    if sz <= 0:
        return 0.0
    ext = Path(filename or "").suffix.lower()
    if ext == ".wav":
        # 16kHz 16-bit mono WAV ~ 32 KB/s
        return round(max(1.0, sz / 32000.0), 1)
    if ext in {".mp3", ".m4a", ".ogg", ".opus"}:
        # 压缩音频典型 ~ 6~16 KB/s
        return round(max(1.0, sz / 8000.0), 1)
    # .amr / .silk 等 QQ 窄带语音典型 ~ 1.6~2.5 KB/s
    return round(max(1.0, sz / 2000.0), 1)


async def preprocess_audio_with_ffmpeg(
    input_path: Path,
    *,
    enabled: bool = True,
    timeout_sec: float = 20.0,
) -> tuple[Path, bool, str, Path | None]:
    """按需调用轻量 ffmpeg 将音频统一转码为 16kHz 单声道 WAV；不可用时无损降级返回原文件。"""
    if not enabled:
        return input_path, False, "已关闭 ffmpeg 预处理，直传原始音频", None
    if input_path.suffix.lower() == ".wav":
        return input_path, False, "原文件已为 WAV 格式，跳过转码", None

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return input_path, False, "当前运行环境未安装 ffmpeg，自动直传原始音频文件", None

    tmp_dir = Path(tempfile.mkdtemp(prefix="dafeiyu_asr_"))
    out_wav = tmp_dir / f"{input_path.stem or 'voice'}.wav"
    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-ar",
            "16000",
            "-ac",
            "1",
            "-f",
            "wav",
            str(out_wav),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        if proc.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 44:
            return out_wav, True, "已通过 ffmpeg 预处理为 16kHz 单声道 WAV", tmp_dir
        err_msg = stderr_bytes.decode("utf-8", errors="ignore").strip()[:160]
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return (
            input_path,
            False,
            f"ffmpeg 预处理跳过（将直传原音频）：{err_msg or '非标准音频封装'}",
            None,
        )
    except (OSError, TimeoutError, ValueError) as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return input_path, False, f"ffmpeg 调用降级为直传原音频：{exc}", None
