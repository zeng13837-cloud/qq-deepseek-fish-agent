"""Phase 16 可插拔双路线 ASR 后端实现与密级智能路由器（云端轻量 API + 宿主机本地绕代理）。"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from app.adapters.asr.base import (
    ASR_PREF_KEY,
    AsrBackendProtocol,
    AsrTranscriptResult,
    default_asr_prefs,
    estimate_audio_duration_sec,
    preprocess_audio_with_ffmpeg,
)
from app.config import Settings, is_placeholder_or_empty
from app.db.core import CoreDatabaseManager
from app.gateway.finops_breaker import (
    BudgetTrippedError,
    FinOpsGateway,
    is_local_or_lan_base_url,
)
from app.pipeline.text_utils import now_cst_iso
from app.services.account_shield import read_global_pref, write_global_pref

logger = logging.getLogger(__name__)


def _build_asr_url(base_url: str, endpoint_suffix: str = "/audio/transcriptions") -> str:
    clean = str(base_url or "").strip().rstrip("/")
    if not clean:
        return ""
    if clean.endswith(("/audio/transcriptions", "/asr")):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}{endpoint_suffix}"
    return f"{clean}/v1{endpoint_suffix}"


def _extract_transcript_text(data: Any) -> str:
    if isinstance(data, dict):
        for key in ("text", "transcript", "result", "content"):
            val = str(data.get(key) or "").strip()
            if val:
                return val
        segs = data.get("segments")
        if isinstance(segs, list):
            joined = " ".join(str(s.get("text") or "").strip() for s in segs if isinstance(s, dict)).strip()
            if joined:
                return joined
    if isinstance(data, str):
        return data.strip()
    return ""


class CloudAsrBackend(AsrBackendProtocol):
    """云端轻量 OpenAI 兼容 /audio/transcriptions 语音转写后端（受 FinOps 预算纳管）。"""

    backend_kind = "cloud"

    def __init__(
        self,
        *,
        settings: Settings,
        finops: FinOpsGateway,
        model_name: str = "FunAudioLLM/SenseVoiceSmall",
        price_per_min_cny: float = 0.02,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.settings = settings
        self.finops = finops
        self.model_name = model_name
        self.price_per_min_cny = max(0.0, float(price_per_min_cny))
        self._http_client_factory = http_client_factory

    def is_configured(self) -> bool:
        return bool(
            str(self.settings.cloud_asr_base_url or "").strip()
            and not is_placeholder_or_empty(self.settings.cloud_asr_api_key)
        )

    def _client(self, base_url: str) -> httpx.AsyncClient:
        if self._http_client_factory is not None:
            return self._http_client_factory()
        proxy = (
            None
            if is_local_or_lan_base_url(base_url)
            else (self.settings.http_proxy.strip() or None)
        )
        return httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=10.0),
            proxy=proxy,
            trust_env=False,
        )

    async def transcribe_file(
        self,
        audio_path: Path,
        *,
        language: str = "zh",
        group_id: str = "",
        estimated_duration_sec: float = 0.0,
    ) -> AsrTranscriptResult:
        if not self.is_configured():
            raise RuntimeError("云端 ASR 尚未配置 CLOUD_ASR_BASE_URL 或 CLOUD_ASR_API_KEY")

        dur_sec = max(1.0, float(estimated_duration_sec or estimate_audio_duration_sec(audio_path.stat().st_size, audio_path.name)))
        est_tokens = max(50, int(dur_sec * 15))
        self.finops.assert_budget_ready(
            module_name="MULTIMODAL_PARSE",
            estimated_tokens=est_tokens,
            group_id=group_id,
            tier_label="ASR_CLOUD",
        )

        target_url = _build_asr_url(self.settings.cloud_asr_base_url)
        raw_bytes = audio_path.read_bytes()
        headers = {"Authorization": f"Bearer {self.settings.cloud_asr_api_key.strip()}"}
        t0 = time.perf_counter()
        async with self._client(self.settings.cloud_asr_base_url) as client:
            resp = await client.post(
                target_url,
                headers=headers,
                data={"model": self.model_name, "language": language},
                files={"file": (audio_path.name, raw_bytes, "audio/wav" if audio_path.suffix == ".wav" else "application/octet-stream")},
            )
            resp.raise_for_status()
            payload = resp.json() if "json" in resp.headers.get("content-type", "").lower() else resp.text

        text_out = _extract_transcript_text(payload)
        if not text_out:
            raise RuntimeError("云端 ASR 返回空转写文本")

        latency_ms = int((time.perf_counter() - t0) * 1000)
        est_cost = round((dur_sec / 60.0) * self.price_per_min_cny, 6)
        billing = self.finops.record_external_usage(
            module_name="MULTIMODAL_PARSE",
            group_id=group_id,
            model_name=self.model_name,
            prompt_tokens=est_tokens,
            completion_tokens=max(10, len(text_out) // 2),
            cost_cny=est_cost,
            latency_ms=latency_ms,
        )
        return AsrTranscriptResult(
            text=text_out,
            backend_kind="cloud",
            engine_name=self.model_name,
            duration_sec=dur_sec,
            preprocessed_wav=False,
            billing=billing,
        )

    async def probe_health(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "ok": False,
                "status": "unconfigured",
                "message": "未配置 CLOUD_ASR_BASE_URL 或 CLOUD_ASR_API_KEY",
            }
        target_url = _build_asr_url(self.settings.cloud_asr_base_url, "/models")
        try:
            async with self._client(self.settings.cloud_asr_base_url) as client:
                resp = await client.get(
                    target_url,
                    headers={"Authorization": f"Bearer {self.settings.cloud_asr_api_key.strip()}"},
                )
            return {
                "ok": resp.status_code < 500,
                "status": "ok" if resp.status_code < 400 else "warn",
                "http_status": resp.status_code,
                "message": f"云端 ASR 接口可达 (HTTP {resp.status_code})",
            }
        except (httpx.HTTPError, OSError) as exc:
            return {"ok": False, "status": "fail", "message": f"云端 ASR 探测失败: {exc}"}


class LocalAsrBackend(AsrBackendProtocol):
    """宿主机本地 Whisper/Faster-Whisper/FunASR HTTP 后端（强制绕过 HTTP_PROXY，0-Token）。"""

    backend_kind = "local"

    def __init__(
        self,
        *,
        settings: Settings,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.settings = settings
        self._http_client_factory = http_client_factory

    def is_configured(self) -> bool:
        return bool(str(self.settings.local_asr_base_url or "").strip())

    def _client(self) -> httpx.AsyncClient:
        if self._http_client_factory is not None:
            return self._http_client_factory()
        base = str(self.settings.local_asr_base_url or "").strip()
        bypass_proxy = is_local_or_lan_base_url(base)
        return httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=8.0),
            proxy=None if bypass_proxy else (self.settings.http_proxy.strip() or None),
            trust_env=False,
        )

    async def transcribe_file(
        self,
        audio_path: Path,
        *,
        language: str = "zh",
        group_id: str = "",
        estimated_duration_sec: float = 0.0,
    ) -> AsrTranscriptResult:
        if not self.is_configured():
            raise RuntimeError("宿主机本地 ASR 未配置 LOCAL_ASR_BASE_URL")
        dur_sec = max(1.0, float(estimated_duration_sec or estimate_audio_duration_sec(audio_path.stat().st_size, audio_path.name)))
        target_url = _build_asr_url(self.settings.local_asr_base_url)
        raw_bytes = audio_path.read_bytes()
        async with self._client() as client:
            resp = await client.post(
                target_url,
                data={"language": language, "model": "whisper-local"},
                files={"file": (audio_path.name, raw_bytes, "audio/wav" if audio_path.suffix == ".wav" else "application/octet-stream")},
            )
            resp.raise_for_status()
            payload = resp.json() if "json" in resp.headers.get("content-type", "").lower() else resp.text
        text_out = _extract_transcript_text(payload)
        if not text_out:
            raise RuntimeError("宿主机本地 ASR 返回空转写文本")
        return AsrTranscriptResult(
            text=text_out,
            backend_kind="local",
            engine_name="host_local_asr",
            duration_sec=dur_sec,
            preprocessed_wav=False,
            billing={
                "provider_id": "local_host_asr",
                "model_name": "host_local_asr",
                "total_tokens": 0,
                "cost_cny": 0.0,
                "usage_source": "ESTIMATED",
                "status": "SUCCESS",
            },
        )

    async def probe_health(self) -> dict[str, Any]:
        if not self.is_configured():
            return {"ok": False, "status": "unconfigured", "message": "未配置 LOCAL_ASR_BASE_URL"}
        base = str(self.settings.local_asr_base_url or "").strip().rstrip("/")
        probe_url = f"{base}/health" if not base.endswith("/health") else base
        try:
            async with self._client() as client:
                resp = await client.get(probe_url)
            return {
                "ok": resp.status_code < 500,
                "status": "ok" if resp.status_code < 400 else "warn",
                "http_status": resp.status_code,
                "proxy_bypassed": is_local_or_lan_base_url(base),
                "message": f"宿主机本地 ASR 可达 (HTTP {resp.status_code}，已自动绕过 HTTP_PROXY)",
            }
        except (httpx.HTTPError, OSError) as exc:
            return {
                "ok": False,
                "status": "fail",
                "proxy_bypassed": is_local_or_lan_base_url(base),
                "message": f"宿主机本地 ASR 不可达（请确认宿主机语音服务已启动）：{exc}",
            }


class PluggableAsrRouter:
    """Phase 16 可插拔双路线 ASR 路由器：按密级分流、0-Token 估费、ffmpeg 预处理与故障兜底。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        finops: FinOpsGateway,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.finops = finops
        self._http_client_factory = http_client_factory
        self._lock = threading.RLock()
        self._custom_backends: dict[str, AsrBackendProtocol] = {}

    def register_backend(self, name: str, backend: AsrBackendProtocol) -> None:
        """供测试或后续插件挂载自定义 ASR 后端实例。"""
        self._custom_backends[str(name).strip().lower()] = backend

    def get_prefs(self) -> dict[str, Any]:
        with self._lock:
            raw = read_global_pref(self.core_db, ASR_PREF_KEY, default_asr_prefs)
            prefs = default_asr_prefs()
            prefs.update(raw or {})
            route = str(prefs.get("preferred_route") or "AUTO").upper()
            if route not in {"AUTO", "CLOUD", "LOCAL"}:
                route = "AUTO"
            prefs["preferred_route"] = route
            prefs["private_prefer_local"] = bool(prefs.get("private_prefer_local", True))
            prefs["private_strict_local"] = bool(prefs.get("private_strict_local", False))
            prefs["ffmpeg_preprocess_enabled"] = bool(prefs.get("ffmpeg_preprocess_enabled", True))
            prefs["cloud_model"] = str(prefs.get("cloud_model") or "FunAudioLLM/SenseVoiceSmall").strip()
            prefs["cloud_price_per_minute_cny"] = max(
                0.0, float(prefs.get("cloud_price_per_minute_cny") or 0.02)
            )
            return prefs

    def update_prefs(
        self,
        *,
        preferred_route: str | None = None,
        private_prefer_local: bool | None = None,
        private_strict_local: bool | None = None,
        cloud_model: str | None = None,
        cloud_price_per_minute_cny: float | None = None,
        ffmpeg_preprocess_enabled: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            prefs = self.get_prefs()
            if preferred_route is not None:
                cand = preferred_route.strip().upper()
                if cand not in {"AUTO", "CLOUD", "LOCAL"}:
                    raise ValueError(f"不支持的 ASR 路由模式: {preferred_route}")
                prefs["preferred_route"] = cand
            if private_prefer_local is not None:
                prefs["private_prefer_local"] = bool(private_prefer_local)
            if private_strict_local is not None:
                prefs["private_strict_local"] = bool(private_strict_local)
            if cloud_model is not None and cloud_model.strip():
                prefs["cloud_model"] = cloud_model.strip()[:120]
            if cloud_price_per_minute_cny is not None:
                prefs["cloud_price_per_minute_cny"] = max(0.0, float(cloud_price_per_minute_cny))
            if ffmpeg_preprocess_enabled is not None:
                prefs["ffmpeg_preprocess_enabled"] = bool(ffmpeg_preprocess_enabled)
            prefs["updated_at"] = now_cst_iso()
            write_global_pref(self.core_db, ASR_PREF_KEY, prefs)
            return prefs

    def _build_backends(self, prefs: dict[str, Any]) -> tuple[AsrBackendProtocol, AsrBackendProtocol]:
        cloud = self._custom_backends.get("cloud") or CloudAsrBackend(
            settings=self.settings,
            finops=self.finops,
            model_name=str(prefs.get("cloud_model") or "FunAudioLLM/SenseVoiceSmall"),
            price_per_min_cny=float(prefs.get("cloud_price_per_minute_cny") or 0.02),
            http_client_factory=self._http_client_factory,
        )
        local = self._custom_backends.get("local") or LocalAsrBackend(
            settings=self.settings,
            http_client_factory=self._http_client_factory,
        )
        return cloud, local

    def get_status(self) -> dict[str, Any]:
        prefs = self.get_prefs()
        cloud, local = self._build_backends(prefs)
        return {
            **prefs,
            "cloud_configured": cloud.is_configured(),
            "local_configured": local.is_configured(),
            "local_asr_base_url": str(self.settings.local_asr_base_url or ""),
            "local_proxy_bypassed": is_local_or_lan_base_url(self.settings.local_asr_base_url),
            "ffmpeg_available": bool(shutil.which("ffmpeg")),
        }

    def resolve_route_order(
        self,
        *,
        visibility_scope: str,
        prefs: dict[str, Any],
    ) -> list[AsrBackendProtocol]:
        cloud, local = self._build_backends(prefs)
        pref_route = str(prefs.get("preferred_route") or "AUTO").upper()
        is_private = str(visibility_scope or "").upper() == "PRIVATE_OWNER"

        if is_private and prefs.get("private_strict_local"):
            return [local] if local.is_configured() else []

        if pref_route == "LOCAL" or (is_private and prefs.get("private_prefer_local") and local.is_configured()):
            candidates = [local, cloud]
        elif pref_route == "CLOUD":
            candidates = [cloud, local]
        else:
            # AUTO：有云端优先走云端省宿主机算力，无云端自动走本地
            candidates = [cloud, local]

        return [b for b in candidates if b.is_configured()]

    def estimate_audio(
        self,
        *,
        att: dict[str, Any],
        local_path: Path | None,
    ) -> dict[str, Any]:
        """0-Token 预估 QQ 语音转写时长、费用与目标路由（Cloud / Local）。"""
        prefs = self.get_prefs()
        vis = str(att.get("visibility_scope") or "PUBLIC_GROUP")
        sz = int(att.get("file_size_bytes") or 0)
        if sz <= 0 and local_path is not None and local_path.is_file():
            sz = int(local_path.stat().st_size)
        fname = str(att.get("original_filename") or (local_path.name if local_path else "voice.amr"))
        dur_sec = estimate_audio_duration_sec(sz, fname)

        chain = self.resolve_route_order(visibility_scope=vis, prefs=prefs)
        if not chain:
            return {
                "can_parse": False,
                "estimated_duration_sec": dur_sec,
                "estimated_tokens": 0,
                "estimated_cost_cny": 0.0,
                "selected_route": "unconfigured",
                "warning": "尚未配置可用语音转写路线：请在 Web 或 .env 中配置 CLOUD_ASR_API_KEY 或启动宿主机 LOCAL_ASR_BASE_URL。",
            }

        primary = chain[0]
        if primary.backend_kind == "local":
            return {
                "can_parse": local_path is not None,
                "estimated_duration_sec": dur_sec,
                "estimated_tokens": 0,
                "estimated_cost_cny": 0.0,
                "selected_route": "local",
                "warning": (
                    f"私密轨优先直连宿主机本地 ASR（预计约 {dur_sec:.1f}s，0-Token 绕过代理）"
                    if vis == "PRIVATE_OWNER"
                    else f"将调用宿主机本地 ASR 转写（预计约 {dur_sec:.1f}s，0-Token 零费用）"
                ),
            }

        est_tokens = max(50, int(dur_sec * 15))
        est_cost = round((dur_sec / 60.0) * float(prefs.get("cloud_price_per_minute_cny") or 0.02), 6)
        return {
            "can_parse": local_path is not None,
            "estimated_duration_sec": dur_sec,
            "estimated_tokens": est_tokens,
            "estimated_cost_cny": est_cost,
            "selected_route": "cloud",
            "warning": f"预计语音约 {dur_sec:.1f}s，批准后走云端 ASR（{prefs['cloud_model']}）并计入 FinOps 账单。",
        }

    async def transcribe(
        self,
        *,
        att: dict[str, Any],
        local_path: Path,
    ) -> AsrTranscriptResult:
        prefs = self.get_prefs()
        vis = str(att.get("visibility_scope") or "PUBLIC_GROUP")
        gid = str(att.get("group_id") or "")
        dur_sec = estimate_audio_duration_sec(
            int(att.get("file_size_bytes") or local_path.stat().st_size),
            str(att.get("original_filename") or local_path.name),
        )
        chain = self.resolve_route_order(visibility_scope=vis, prefs=prefs)
        if not chain:
            if vis == "PRIVATE_OWNER" and prefs.get("private_strict_local"):
                raise RuntimeError("已开启「私密语音严禁出云」，请先在宿主机启动本地 ASR 服务后再试。")
            raise RuntimeError("未检测到已配置的云端或本地 ASR 后端，保留原音频文件待补充配置。")

        prepared_path, did_wav, prep_note, tmp_dir = await preprocess_audio_with_ffmpeg(
            local_path,
            enabled=bool(prefs.get("ffmpeg_preprocess_enabled", True)),
        )
        errors: list[str] = []
        last_budget_err: BudgetTrippedError | None = None
        try:
            for backend in chain:
                try:
                    res = await backend.transcribe_file(
                        prepared_path,
                        group_id=gid,
                        estimated_duration_sec=dur_sec,
                    )
                    return AsrTranscriptResult(
                        text=res.text,
                        backend_kind=res.backend_kind,
                        engine_name=res.engine_name,
                        duration_sec=res.duration_sec,
                        preprocessed_wav=did_wav,
                        preprocess_note=prep_note,
                        billing=res.billing,
                    )
                except BudgetTrippedError as exc:
                    last_budget_err = exc
                    errors.append(f"[{backend.backend_kind}] {exc}")
                    logger.warning("ASR 后端 %s 触发预算熔断: %s", backend.backend_kind, exc)
                except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
                    errors.append(f"[{backend.backend_kind}] {exc}")
                    logger.warning("ASR 后端 %s 调用失败，尝试回退或报错: %s", backend.backend_kind, exc)
            if last_budget_err is not None and len(errors) == 1:
                raise last_budget_err
            raise RuntimeError("双路线 ASR 均失败：" + "；".join(errors))
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    async def test_connectivity(self, route: str = "ALL") -> dict[str, Any]:
        prefs = self.get_prefs()
        cloud, local = self._build_backends(prefs)
        target = route.strip().upper()
        out: dict[str, Any] = {}
        if target in {"ALL", "CLOUD"}:
            out["cloud"] = await cloud.probe_health()
        if target in {"ALL", "LOCAL"}:
            out["local"] = await local.probe_health()
        out["ffmpeg_available"] = bool(shutil.which("ffmpeg"))
        return out
