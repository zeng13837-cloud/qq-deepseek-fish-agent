"""OneBot v11 协议适配层（反向 WebSocket、心跳监控、限流与 RPC 调用封装；严禁 import LLM）。"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from app.config import is_placeholder_or_empty

logger = logging.getLogger(__name__)
_CST = timedelta(hours=8)


def _now_cst_iso() -> str:
    return (datetime.now(UTC) + _CST).isoformat(timespec="milliseconds")


class OneBotAPIError(RuntimeError):
    """OneBot 协议调用失败或连接不可用异常。"""


class AsyncRateLimiter:
    """面向主动外呼/拉取接口的最小间隔防风控限流器。"""

    def __init__(self, min_interval_sec: float = 0.5) -> None:
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self._lock = asyncio.Lock()
        self._last_call_monotonic: float = 0.0

    async def acquire(self) -> None:
        if self.min_interval_sec <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_call_monotonic
            if elapsed < self.min_interval_sec:
                await asyncio.sleep(self.min_interval_sec - elapsed)
            self._last_call_monotonic = time.monotonic()


def normalize_onebot_segments(raw_message: Any) -> list[dict[str, Any]]:
    """将 OneBot 消息体统一规整为标准 segment 字典列表。"""
    if isinstance(raw_message, list):
        return [
            seg if isinstance(seg, dict) else {"type": "text", "data": {"text": str(seg)}}
            for seg in raw_message
        ]
    if isinstance(raw_message, str):
        return [{"type": "text", "data": {"text": raw_message}}] if raw_message else []
    return []


def extract_plain_text(segments: list[dict[str, Any]], fallback_raw: str = "") -> str:
    """按图文混排原始顺序提取纯文本视图（不丢失文字衔接）。"""
    parts: list[str] = []
    for seg in segments:
        seg_type = seg.get("type")
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        if seg_type == "text":
            parts.append(str(data.get("text", "")))
        elif seg_type == "at":
            qq = data.get("qq", "")
            parts.append(f"@{qq}" if qq != "all" else "@全体成员")
    joined = "".join(parts).strip()
    return joined or fallback_raw.strip()


EventCallback = Callable[[dict[str, Any]], Awaitable[Any]]
LifecycleCallback = Callable[[], Awaitable[Any]]


class OneBotV11Adapter:
    """NapCatQQ OneBot v11 反向 WebSocket 适配与并发 RPC 调度器。"""

    def __init__(
        self,
        ws_token: str,
        rate_limit_min_interval_ms: int = 500,
    ) -> None:
        self._ws_token = ws_token
        self._rate_limiter = AsyncRateLimiter(rate_limit_min_interval_ms / 1000.0)
        self._ws: WebSocket | None = None
        self._send_lock = asyncio.Lock()
        self._pending_echoes: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()

        self.on_event: EventCallback | None = None
        self.on_connected: LifecycleCallback | None = None
        self.on_disconnected: Callable[[str], Awaitable[Any]] | None = None

        self.connected: bool = False
        self.bot_qq_id: str = ""
        self.connected_at: str | None = None
        self.last_heartbeat_at: float | None = None
        self.last_event_at: str | None = None
        self.last_disconnect_at: str | None = None

    def authenticate_websocket(self, websocket: WebSocket) -> bool:
        """恒定时间校验反向 WebSocket 鉴权令牌，禁止未授权接入。"""
        if is_placeholder_or_empty(self._ws_token):
            return False
        auth_header = websocket.headers.get("authorization", "")
        token = ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
        if not token:
            token = websocket.query_params.get("access_token", "").strip()
        if not token:
            return False
        return hmac.compare_digest(token.encode("utf-8"), self._ws_token.encode("utf-8"))

    def is_heartbeat_stale(self, timeout_sec: int) -> bool:
        """判断在线连接是否发生心跳静默超时。"""
        if not self.connected or self.last_heartbeat_at is None:
            return False
        return (time.monotonic() - self.last_heartbeat_at) > max(10, timeout_sec)

    def status_snapshot(self) -> dict[str, Any]:
        """返回适配器当前只读健康状态快照。"""
        heartbeat_age_sec = (
            round(time.monotonic() - self.last_heartbeat_at, 1)
            if self.last_heartbeat_at is not None
            else None
        )
        return {
            "connected": self.connected,
            "bot_qq_id": self.bot_qq_id,
            "connected_at": self.connected_at,
            "last_event_at": self.last_event_at,
            "last_disconnect_at": self.last_disconnect_at,
            "heartbeat_age_sec": heartbeat_age_sec,
        }

    def _spawn_task(self, coro: Awaitable[Any]) -> None:
        task = asyncio.create_task(coro)  # type: ignore[arg-type]
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def handle_websocket(self, websocket: WebSocket) -> None:
        """接管反向 WebSocket 会话并分流 API 回包、心跳与业务事件。"""
        await websocket.accept()
        self._ws = websocket
        self.connected = True
        self.connected_at = _now_cst_iso()
        self.last_heartbeat_at = time.monotonic()
        self.bot_qq_id = websocket.headers.get("x-self-id", self.bot_qq_id).strip()

        connected_notified = False
        disconnect_reason = "连接正常关闭"

        try:
            if self.on_connected is not None:
                connected_notified = True
                self._spawn_task(self.on_connected())

            while True:
                raw_text = await websocket.receive_text()
                try:
                    payload = json.loads(raw_text)
                except json.JSONDecodeError:
                    logger.warning("忽略非法 JSON OneBot 帧")
                    continue
                if not isinstance(payload, dict):
                    continue

                if payload.get("self_id") and not self.bot_qq_id:
                    self.bot_qq_id = str(payload["self_id"])

                # 1. RPC API 回包匹配
                echo = payload.get("echo")
                if echo and str(echo) in self._pending_echoes:
                    fut = self._pending_echoes.get(str(echo))
                    if fut and not fut.done():
                        fut.set_result(payload)
                    continue

                # 2. 元事件心跳与生命周期
                post_type = payload.get("post_type")
                if post_type == "meta_event":
                    meta_type = payload.get("meta_event_type")
                    if meta_type == "heartbeat":
                        self.last_heartbeat_at = time.monotonic()
                    elif meta_type == "lifecycle" and payload.get("sub_type") == "connect":
                        self.last_heartbeat_at = time.monotonic()
                        if self.on_connected is not None and not connected_notified:
                            connected_notified = True
                            self._spawn_task(self.on_connected())
                    continue

                # 3. 业务事件（群聊/私聊/撤回等）
                self.last_event_at = _now_cst_iso()
                self.last_heartbeat_at = time.monotonic()
                if self.on_event is not None:
                    await self.on_event(payload)

        except WebSocketDisconnect as exc:
            disconnect_reason = f"OneBot WebSocket 断开 (code={exc.code})"
            logger.warning(disconnect_reason)
        except Exception as exc:
            disconnect_reason = f"OneBot WebSocket 异常中断: {exc}"
            logger.exception("OneBot WebSocket 会话异常")
        finally:
            self.connected = False
            self._ws = None
            self.last_disconnect_at = _now_cst_iso()
            for fut in self._pending_echoes.values():
                if not fut.done():
                    fut.set_exception(OneBotAPIError(disconnect_reason))
            self._pending_echoes.clear()
            if self.on_disconnected is not None:
                self._spawn_task(self.on_disconnected(disconnect_reason))

    async def call_api(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> Any:
        """通过活动反向 WebSocket 下发 OneBot v11 Action 并异步等待回包。"""
        ws = self._ws
        if not self.connected or ws is None:
            raise OneBotAPIError(f"OneBot 未连接，无法调用接口 {action}")

        await self._rate_limiter.acquire()
        echo = f"dfy_{uuid.uuid4().hex}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_echoes[echo] = fut

        request_body = json.dumps(
            {"action": action, "params": params or {}, "echo": echo},
            ensure_ascii=False,
        )
        try:
            async with self._send_lock:
                await ws.send_text(request_body)
            response = await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError as exc:
            raise OneBotAPIError(f"调用 OneBot 接口 {action} 超时 ({timeout}s)") from exc
        finally:
            self._pending_echoes.pop(echo, None)

        status_val = str(response.get("status", "ok")).lower()
        retcode = response.get("retcode", 0)
        if status_val == "failed" or (isinstance(retcode, int) and retcode not in (0, 1)):
            msg = response.get("wording") or response.get("message") or f"retcode={retcode}"
            raise OneBotAPIError(f"OneBot 接口 {action} 返回失败: {msg}")
        return response.get("data")

    async def get_group_member_info(self, group_id: str, user_id: str) -> dict[str, Any]:
        data = await self.call_api(
            "get_group_member_info",
            {"group_id": int(group_id), "user_id": int(user_id), "no_cache": True},
        )
        return data if isinstance(data, dict) else {}

    async def get_group_msg_history(
        self,
        group_id: str,
        message_seq: str | int | None = None,
        count: int = 20,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"group_id": int(group_id), "count": int(count)}
        if message_seq is not None and str(message_seq).strip():
            params["message_seq"] = int(message_seq) if str(message_seq).isdigit() else message_seq
        data = await self.call_api("get_group_msg_history", params)
        if isinstance(data, dict):
            msgs = data.get("messages", [])
            return [m for m in msgs if isinstance(m, dict)]
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
        return []

    async def get_group_root_files(self, group_id: str) -> dict[str, Any]:
        data = await self.call_api("get_group_root_files", {"group_id": int(group_id)})
        return data if isinstance(data, dict) else {}

    async def get_group_files_by_folder(self, group_id: str, folder_id: str) -> dict[str, Any]:
        data = await self.call_api(
            "get_group_files_by_folder",
            {"group_id": int(group_id), "folder_id": folder_id},
        )
        return data if isinstance(data, dict) else {}

    async def get_group_file_url(
        self, group_id: str, file_id: str, busid: int | None = None
    ) -> str:
        """0-Token 获取存量群文件临时下载链接（供人工批准解析前落盘使用）。"""
        params: dict[str, Any] = {"group_id": int(group_id), "file_id": file_id}
        if busid is not None:
            params["busid"] = int(busid)
        data = await self.call_api("get_group_file_url", params)
        if isinstance(data, dict):
            return str(data.get("url") or "").strip()
        return ""

    async def get_image(self, file_ref: str) -> dict[str, Any]:
        data = await self.call_api("get_image", {"file": file_ref})
        return data if isinstance(data, dict) else {}

    async def get_forward_msg(self, forward_id: str) -> list[dict[str, Any]]:
        data = await self.call_api("get_forward_msg", {"id": forward_id})
        if isinstance(data, dict):
            msgs = data.get("messages", [])
            return [m for m in msgs if isinstance(m, dict)]
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
        return []

    async def send_private_msg(self, user_id: str, message: str) -> dict[str, Any]:
        data = await self.call_api(
            "send_private_msg",
            {"user_id": int(user_id), "message": message},
        )
        return data if isinstance(data, dict) else {}

    async def send_group_msg(self, group_id: str, message: str) -> dict[str, Any]:
        data = await self.call_api(
            "send_group_msg",
            {"group_id": int(group_id), "message": message},
        )
        return data if isinstance(data, dict) else {}

    async def delete_msg(self, message_id: str | int) -> Any:
        mid = int(message_id) if str(message_id).isdigit() else str(message_id)
        return await self.call_api("delete_msg", {"message_id": mid})

    async def set_group_ban(
        self, group_id: str, user_id: str, duration: int = 600
    ) -> Any:
        return await self.call_api(
            "set_group_ban",
            {
                "group_id": int(group_id),
                "user_id": int(user_id),
                "duration": max(0, int(duration)),
            },
        )

    async def set_group_kick(
        self, group_id: str, user_id: str, reject_add_request: bool = False
    ) -> Any:
        return await self.call_api(
            "set_group_kick",
            {
                "group_id": int(group_id),
                "user_id": int(user_id),
                "reject_add_request": bool(reject_add_request),
            },
        )

    async def set_group_add_request(
        self, flag: str, sub_type: str = "add", approve: bool = True, reason: str = ""
    ) -> Any:
        params: dict[str, Any] = {
            "flag": str(flag),
            "sub_type": str(sub_type or "add"),
            "approve": bool(approve),
        }
        if reason:
            params["reason"] = reason
        return await self.call_api("set_group_add_request", params)
