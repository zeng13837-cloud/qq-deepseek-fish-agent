"""0-Token 静默采集、防裂图异步落盘、断点补拉与手工导入服务（严禁 import LLM）。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.adapters.onebot_v11 import (
    OneBotAPIError,
    OneBotV11Adapter,
    extract_plain_text,
    normalize_onebot_segments,
)
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.pipeline.card_unpacker import (
    detect_platform,
    extract_urls_from_text,
    normalize_url,
    unpack_json_card,
    unpack_share_text_hint,
    unpack_xml_card,
)
from app.pipeline.noise_filter import (
    is_github_arsenal_command,
    is_local_noise_segments,
    is_private_capture_command,
    is_system_command_text,
    strip_github_arsenal_prefix,
    strip_private_capture_prefix,
)

logger = logging.getLogger(__name__)
_CST = timedelta(hours=8)
_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9._\-\u4e00-\u9fff]+")


def _now_cst() -> datetime:
    return datetime.now(UTC) + _CST


def _now_cst_iso() -> str:
    return _now_cst().isoformat(timespec="milliseconds")


def _make_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _safe_filename(name: str, default: str = "attachment.bin") -> str:
    cleaned = _SAFE_NAME_RE.sub("_", Path(name or default).name).strip("._")
    if not cleaned:
        return default
    return cleaned[:120]


@dataclass(frozen=True)
class StreamSaveResult:
    """流式文件落盘结果。"""

    status: str  # DOWNLOADED | SKIPPED_TOO_LARGE
    size_bytes: int
    sha256_hash: str | None
    local_rel_path: str | None


async def stream_save_bytes_to_vault(
    chunks: AsyncIterator[bytes],
    original_filename: str,
    raw_attachments_dir: Path,
    max_bytes: int,
) -> StreamSaveResult:
    """分块流式写入附件并计算 SHA-256；超限即刻断流清理临时文件以防爆盘爆内存。"""
    tmp_dir = raw_attachments_dir / ".tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f"{uuid.uuid4().hex}.part"

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with tmp_path.open("wb") as fp:
            async for chunk in chunks:
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    fp.close()
                    tmp_path.unlink(missing_ok=True)
                    return StreamSaveResult(
                        status="SKIPPED_TOO_LARGE",
                        size_bytes=total_bytes,
                        sha256_hash=None,
                        local_rel_path=None,
                    )
                hasher.update(chunk)
                fp.write(chunk)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    sha256_hex = hasher.hexdigest()
    month_dir = _now_cst().strftime("%Y-%m")
    safe_name = _safe_filename(original_filename)
    rel_path = f"{month_dir}/{sha256_hex[:16]}_{safe_name}"
    dest_path = raw_attachments_dir / rel_path
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    if dest_path.exists():
        tmp_path.unlink(missing_ok=True)
    else:
        tmp_path.replace(dest_path)

    return StreamSaveResult(
        status="DOWNLOADED",
        size_bytes=total_bytes,
        sha256_hash=sha256_hex,
        local_rel_path=rel_path,
    )


async def _iter_single_bytes(data: bytes, chunk_size: int = 65536) -> AsyncIterator[bytes]:
    for idx in range(0, len(data), chunk_size):
        yield data[idx : idx + chunk_size]


def _extract_forward_preview_text(nodes: list[dict[str, Any]], depth: int = 0) -> str:
    """0-Token 递归提取合并转发聊天记录节点纯文本预览。"""
    if depth > 4:
        return ""
    lines: list[str] = []
    indent = "  " * depth
    for node in nodes:
        data = node.get("data") if isinstance(node.get("data"), dict) else node
        sender = data.get("nickname") or data.get("name") or ""
        if not sender and isinstance(node.get("sender"), dict):
            sender = node["sender"].get("nickname") or node["sender"].get("card") or ""
        raw_content = data.get("content") if "content" in data else node.get("message")
        if isinstance(raw_content, list):
            segs = normalize_onebot_segments(raw_content)
            text_part = extract_plain_text(segs)
            lines.append(f"{indent}- {sender or '群友'}: {text_part}".strip())
            nested = [s for s in segs if s.get("type") == "node" or s.get("type") == "forward"]
            if nested:
                sub_text = _extract_forward_preview_text(nested, depth + 1)
                if sub_text:
                    lines.append(sub_text)
        elif isinstance(raw_content, str) and raw_content.strip():
            lines.append(f"{indent}- {sender or '群友'}: {raw_content.strip()}")
    return "\n".join(lines)


class IngestService:
    """统一管理 0-Token 群/私聊录制、防裂图下载、断连补拉、存量群文件扫描与 Web 上传。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        settings: Settings,
        onebot: OneBotV11Adapter | None = None,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.onebot = onebot
        self._http_client_factory = http_client_factory or self._default_http_client
        self._download_semaphore = asyncio.Semaphore(3)
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._backfill_lock = asyncio.Lock()

        self.backfill_status: dict[str, Any] = {
            "last_run_at": None,
            "last_result": "NOT_RUN",
            "fetched_count": 0,
            "inserted_count": 0,
            "duplicate_count": 0,
            "gap_warning": False,
            "gap_warning_message": "",
        }

    def _default_http_client(self) -> httpx.AsyncClient:
        proxy = self.settings.http_proxy.strip() or None
        return httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
            proxy=proxy,
        )

    def _spawn_bg_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def drain_background_tasks(self) -> None:
        """等待当前所有后台下载任务完成（供测试与优雅停机使用）。"""
        while self._bg_tasks:
            pending = list(self._bg_tasks)
            await asyncio.gather(*pending, return_exceptions=True)

    async def handle_onebot_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """统一分流 OneBot 消息事件与群撤回通知（0-Token）。"""
        post_type = event.get("post_type")
        if post_type == "notice" and event.get("notice_type") == "group_recall":
            return self._handle_group_recall(event)
        if post_type == "message":
            return self.ingest_message_event(event)
        return {"accepted": False, "reason": f"ignored_post_type:{post_type}"}

    def _handle_group_recall(self, event: dict[str, Any]) -> dict[str, Any]:
        group_id = str(event.get("group_id", "")).strip()
        msg_id = str(event.get("message_id", "")).strip()
        if not group_id or not msg_id:
            return {"accepted": False, "reason": "invalid_recall_payload"}

        now_iso = _now_cst_iso()
        with self.core_db.session() as session:
            result = session.execute(
                text(
                    """
                    UPDATE raw_messages
                    SET is_recalled = 1, recalled_at = :recalled_at, updated_at = :recalled_at
                    WHERE visibility_scope = 'PUBLIC_GROUP'
                      AND group_id = :group_id
                      AND onebot_message_id = :msg_id
                    """
                ),
                {"recalled_at": now_iso, "group_id": group_id, "msg_id": msg_id},
            )
            updated = int(result.rowcount or 0)
        on_recall = getattr(self, "on_group_recall", None)
        if callable(on_recall):
            on_recall(group_id, msg_id)
        return {"accepted": True, "action": "group_recall", "updated_rows": updated}

    def _upsert_member_identity(
        self,
        session: Any,
        qq_user_id: str,
        nickname: str,
        is_master: bool,
        now_iso: str,
    ) -> None:
        row = session.execute(
            text(
                "SELECT latest_nickname, nickname_history_json, is_master "
                "FROM member_identities WHERE qq_user_id = :qq"
            ),
            {"qq": qq_user_id},
        ).mappings().first()

        if row is None:
            history = [nickname] if nickname else []
            session.execute(
                text(
                    """
                    INSERT INTO member_identities (
                        qq_user_id, latest_nickname, nickname_history_json,
                        is_master, first_seen_at, last_seen_at
                    ) VALUES (:qq, :nick, :history, :is_master, :now_iso, :now_iso)
                    """
                ),
                {
                    "qq": qq_user_id,
                    "nick": nickname,
                    "history": json.dumps(history, ensure_ascii=False),
                    "is_master": 1 if is_master else 0,
                    "now_iso": now_iso,
                },
            )
            return

        history_list: list[str] = json.loads(row["nickname_history_json"] or "[]")
        old_nick = str(row["latest_nickname"] or "")
        next_nick = nickname or old_nick
        if nickname and nickname != old_nick:
            if old_nick and old_nick not in history_list:
                history_list.append(old_nick)
            if nickname not in history_list:
                history_list.append(nickname)

        session.execute(
            text(
                """
                UPDATE member_identities
                SET latest_nickname = :nick,
                    nickname_history_json = :history,
                    is_master = :is_master,
                    last_seen_at = :now_iso
                WHERE qq_user_id = :qq
                """
            ),
            {
                "qq": qq_user_id,
                "nick": next_nick,
                "history": json.dumps(history_list, ensure_ascii=False),
                "is_master": 1 if (is_master or row["is_master"]) else 0,
                "now_iso": now_iso,
            },
        )

    @staticmethod
    def _has_markdown_file_segment(segments: list[dict[str, Any]] | None) -> bool:
        for seg in segments or []:
            if str(seg.get("type") or "").strip() == "file":
                data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
                fname = str(data.get("name") or data.get("file") or "").strip().lower()
                if fname.endswith((".md", ".markdown")):
                    return True
        return False

    def _is_group_allowed(self, group_id: str) -> bool:
        gid = str(group_id or "").strip()
        if not gid or gid == "GLOBAL_OWNER":
            return False
        env_groups = self.settings.resolved_target_group_ids()
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    "SELECT qq_group_id, dynamic_schema_json FROM group_profiles "
                    "WHERE id != 'GLOBAL_OWNER' AND COALESCE(qq_group_id, '') != 'GLOBAL_OWNER' "
                    "AND qq_group_id IS NOT NULL AND TRIM(qq_group_id) != ''"
                )
            ).mappings().all()
        db_active: dict[str, bool] = {}
        for r in rows:
            qg = str(r["qq_group_id"]).strip()
            active = True
            if r["dynamic_schema_json"]:
                try:
                    dyn = json.loads(str(r["dynamic_schema_json"]))
                    rt = dyn.get("_group_runtime") if isinstance(dyn, dict) else None
                    if isinstance(rt, dict) and "is_active" in rt:
                        active = bool(rt["is_active"])
                except ValueError:
                    pass
            db_active[qg] = active
        if gid in db_active:
            return db_active[gid]
        if gid in env_groups:
            return True
        return not env_groups and not db_active

    def _resolve_group_ingest_context(self, session: Any, group_id: str) -> dict[str, Any]:
        gid = str(group_id or "").strip()
        row = None
        if gid and gid != "GLOBAL_OWNER":
            row = session.execute(
                text(
                    "SELECT id, agent_id, active_phase, project_id, scene_template, "
                    "attention_radar_json, dynamic_schema_json "
                    "FROM group_profiles WHERE qq_group_id = :gid AND id != 'GLOBAL_OWNER' LIMIT 1"
                ),
                {"gid": gid},
            ).mappings().first()
        if row is None:
            row = session.execute(
                text(
                    "SELECT id, agent_id, active_phase, project_id, scene_template, "
                    "attention_radar_json, dynamic_schema_json "
                    "FROM group_profiles WHERE id = :pid LIMIT 1"
                ),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()
        if row is None:
            return {
                "profile_id": DEFAULT_PROFILE_ID,
                "agent_id": DEFAULT_AGENT_ID,
                "active_phase": "INCUBATION",
                "project_id": "proj_default",
                "group_type": "INCUBATION",
                "inbox_ingest_mode": "ALL_MESSAGES",
                "allow_stranger_file_download": True,
                "radar_keywords": [],
            }
        dyn = {}
        try:
            dyn = json.loads(str(row["dynamic_schema_json"] or "{}"))
        except ValueError:
            dyn = {}
        rt = dyn.get("_group_runtime") if isinstance(dyn, dict) and isinstance(dyn.get("_group_runtime"), dict) else {}
        gtype = str(rt.get("group_type") or "").upper()
        if gtype not in {"INCUBATION", "FILE_MANAGER", "PUBLIC_OPERATION"}:
            tpl = str(row["scene_template"] or "").upper()
            if "FILE" in tpl:
                gtype = "FILE_MANAGER"
            elif "PUBLIC" in tpl:
                gtype = "PUBLIC_OPERATION"
            else:
                gtype = "INCUBATION"
        default_mode = {
            "INCUBATION": "ALL_MESSAGES",
            "FILE_MANAGER": "FILES_AND_LINKS_ONLY",
            "PUBLIC_OPERATION": "RADAR_OR_MANUAL_ONLY",
        }[gtype]
        ingest_mode = str(rt.get("inbox_ingest_mode") or default_mode).upper()
        allow_stranger_dl = bool(
            rt.get("allow_stranger_file_download", gtype == "INCUBATION")
        )
        radar = {}
        try:
            radar = json.loads(str(row["attention_radar_json"] or "{}"))
        except ValueError:
            radar = {}
        kws = [
            str(k).strip().lower()
            for k in (
                (radar.get("keywords") or []) + (radar.get("topics") or [])
                if isinstance(radar, dict)
                else []
            )
            if str(k).strip()
        ]
        return {
            "profile_id": str(row["id"]),
            "agent_id": str(row["agent_id"] or DEFAULT_AGENT_ID),
            "active_phase": str(row["active_phase"] or "INCUBATION"),
            "project_id": str(row["project_id"] or "proj_default"),
            "group_type": gtype,
            "inbox_ingest_mode": ingest_mode,
            "allow_stranger_file_download": allow_stranger_dl,
            "radar_keywords": kws,
        }

    def _parse_message_route(
        self,
        event: dict[str, Any],
        plain_text: str,
        source_type_override: str | None,
        segments: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str, str, str] | None:
        """校验消息归属并返回 (visibility_scope, source_type, group_id, cleaned_text)。"""
        msg_type = str(event.get("message_type", "")).strip()
        master_qq = self.settings.master_qq_id.strip()

        if msg_type == "group":
            group_id = str(event.get("group_id", "")).strip()
            if not self._is_group_allowed(group_id):
                return None
            source_type = source_type_override or "QQ_GROUP"
            return "PUBLIC_GROUP", source_type, group_id, plain_text

        if msg_type == "private":
            user_id = str(event.get("user_id", "")).strip()
            if not master_qq or user_id != master_qq:
                return None
            if is_private_capture_command(plain_text):
                return "PRIVATE_OWNER", "QQ_PRIVATE", "", strip_private_capture_prefix(plain_text)
            if is_github_arsenal_command(plain_text):
                return "PRIVATE_OWNER", "QQ_PRIVATE", "", strip_github_arsenal_prefix(plain_text)
            if self._has_markdown_file_segment(segments):
                return "PRIVATE_OWNER", "QQ_PRIVATE", "", plain_text
            return None

        return None

    def _collect_attachment_specs(
        self,
        segments: list[dict[str, Any]],
        plain_text: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None, str | None]:
        """从 OneBot 消息段原子抽取卡片解包、引用链、合并转发与附件待处理描述。"""
        unpacked_cards: list[dict[str, Any]] = []
        att_specs: list[dict[str, Any]] = []
        reply_to_id: str | None = None
        forward_root_id: str | None = None
        seen_urls: set[str] = set()

        for seg in segments:
            seg_type = str(seg.get("type", "")).strip()
            data = seg.get("data") if isinstance(seg.get("data"), dict) else {}

            if seg_type == "reply" and reply_to_id is None:
                if data.get("id") is not None:
                    reply_to_id = str(data["id"])
            elif seg_type == "json":
                card = unpack_json_card(data.get("data", ""))
                if card:
                    unpacked_cards.append(card)
                    norm_u = card.get("normalized_url") or ""
                    if norm_u and norm_u not in seen_urls:
                        seen_urls.add(norm_u)
                    plat_lbl = card.get("platform_label") or card.get("app_name") or ""
                    card_lines = [
                        f"# {card.get('title', '')}",
                        "",
                        f"- 平台：{plat_lbl}",
                        f"- 来源：{card.get('app_name', '')}",
                        f"- 链接：{card.get('target_url', '')}",
                    ]
                    if card.get("author"):
                        card_lines.append(f"- 作者：{card.get('author')}")
                    if card.get("cover_url"):
                        card_lines.append(f"- 封面：{card.get('cover_url')}")
                    card_lines.append(f"- 摘要：{card.get('summary', '')}")
                    att_specs.append(
                        {
                            "attachment_type": "JSON_CARD",
                            "normalized_url": norm_u or None,
                            "original_filename": card.get("title") or card.get("app_name") or "JSON卡片",
                            "download_status": "METADATA_ONLY",
                            "extracted_text_md": "\n".join(card_lines).strip(),
                        }
                    )
            elif seg_type == "xml":
                card = unpack_xml_card(str(data.get("data", "")))
                if card:
                    unpacked_cards.append(card)
                    norm_u = card.get("normalized_url") or ""
                    if norm_u and norm_u not in seen_urls:
                        seen_urls.add(norm_u)
                    att_specs.append(
                        {
                            "attachment_type": "JSON_CARD",
                            "normalized_url": norm_u or None,
                            "original_filename": card.get("title") or "XML卡片",
                            "download_status": "METADATA_ONLY",
                            "extracted_text_md": (
                                f"# {card.get('title', '')}\n\n"
                                f"- 链接：{card.get('target_url', '')}\n"
                                f"- 摘要：{card.get('summary', '')}"
                            ).strip(),
                        }
                    )
            elif seg_type == "image":
                url = str(data.get("url") or "").strip()
                file_ref = str(data.get("file") or data.get("filename") or "image.jpg").strip()
                declared_size = int(data.get("file_size") or 0)
                att_specs.append(
                    {
                        "attachment_type": "IMAGE",
                        "normalized_url": normalize_url(url) if url else None,
                        "source_url": url,
                        "file_ref": file_ref,
                        "original_filename": Path(file_ref).name or "image.jpg",
                        "mime_type": "image/jpeg",
                        "file_size_bytes": declared_size,
                        "download_status": "PENDING",
                    }
                )
            elif seg_type == "file":
                url = str(data.get("url") or "").strip()
                file_name = str(data.get("name") or data.get("file") or "group_file.bin").strip()
                file_id = str(data.get("file_id") or data.get("id") or "").strip()
                declared_size = int(data.get("size") or data.get("file_size") or 0)
                att_specs.append(
                    {
                        "attachment_type": "DOCUMENT",
                        "normalized_url": normalize_url(url) if url else (f"qqfile://{file_id}" if file_id else None),
                        "source_url": url,
                        "file_ref": file_id or file_name,
                        "original_filename": file_name,
                        "file_size_bytes": declared_size,
                        "download_status": "PENDING" if url else "METADATA_ONLY",
                    }
                )
            elif seg_type == "forward":
                fwd_id = str(data.get("id") or "").strip()
                if fwd_id and forward_root_id is None:
                    forward_root_id = fwd_id
                content_nodes = data.get("content") if isinstance(data.get("content"), list) else []
                preview = _extract_forward_preview_text(content_nodes) if content_nodes else ""
                att_specs.append(
                    {
                        "attachment_type": "FORWARD_BUNDLE",
                        "file_ref": fwd_id,
                        "original_filename": f"合并转发_{fwd_id or 'bundle'}",
                        "download_status": "METADATA_ONLY",
                        "parse_status": "PARSED" if preview else "UNPARSED",
                        "extracted_text_md": preview or None,
                    }
                )
            elif seg_type in ("record", "audio"):
                url = str(data.get("url") or "").strip()
                file_ref = str(data.get("file") or data.get("filename") or "voice_record.amr").strip()
                declared_size = int(data.get("file_size") or 0)
                att_specs.append(
                    {
                        "attachment_type": "AUDIO_PLACEHOLDER",
                        "normalized_url": normalize_url(url) if url else None,
                        "source_url": url,
                        "file_ref": file_ref,
                        "original_filename": Path(file_ref).name or "voice_record.amr",
                        "mime_type": "audio/amr",
                        "file_size_bytes": declared_size,
                        "download_status": "PENDING" if url else "METADATA_ONLY",
                    }
                )
            elif seg_type == "video":
                att_specs.append(
                    {
                        "attachment_type": "VIDEO_PLACEHOLDER",
                        "original_filename": str(data.get("file") or "short_video"),
                        "download_status": "METADATA_ONLY",
                    }
                )

        share_hint = unpack_share_text_hint(plain_text)
        for url in extract_urls_from_text(plain_text):
            norm_u = normalize_url(url)
            if norm_u and norm_u not in seen_urls:
                seen_urls.add(norm_u)
                plat_code, plat_lbl = detect_platform(url=norm_u)
                hint_md = None
                if share_hint and share_hint.get("normalized_url") == norm_u and share_hint.get("summary"):
                    tags_str = "、".join(share_hint.get("hashtags") or [])
                    hint_md = "\n".join(
                        p
                        for p in (
                            f"- 平台：{plat_lbl} ({plat_code})",
                            f"- 分享链接：{url}",
                            f"- 附带文案：{share_hint.get('summary', '')}",
                            f"- 标签：{tags_str}" if tags_str else "",
                        )
                        if p
                    )
                att_specs.append(
                    {
                        "attachment_type": "LINK",
                        "normalized_url": norm_u,
                        "original_filename": url[:120],
                        "download_status": "METADATA_ONLY",
                        "extracted_text_md": hint_md,
                    }
                )

        return unpacked_cards, att_specs, reply_to_id, forward_root_id

    def ingest_message_event(
        self,
        event: dict[str, Any],
        source_type_override: str | None = None,
        schedule_downloads: bool = True,
    ) -> dict[str, Any]:
        """0-Token 原子落盘单条群聊/私聊消息，并在事务外调度异步防裂图下载。"""
        segments = normalize_onebot_segments(event.get("message"))
        plain_text = extract_plain_text(segments, str(event.get("raw_message", "")))
        routed = self._parse_message_route(event, plain_text, source_type_override, segments=segments)
        if routed is None:
            return {"accepted": False, "reason": "filtered_by_scope_or_prefix"}

        visibility_scope, source_type, group_id, stored_text = routed
        onebot_msg_id = str(event.get("message_id", "")).strip() or None
        sender_qq_id = str(event.get("user_id", "")).strip()
        sender_info = event.get("sender") if isinstance(event.get("sender"), dict) else {}
        nickname = str(sender_info.get("nickname") or "").strip()
        card_snapshot = str(sender_info.get("card") or nickname).strip()
        msg_ts = int(event.get("time") or time.time())
        now_iso = _now_cst_iso()

        is_cmd = (
            1
            if (visibility_scope == "PUBLIC_GROUP" and is_system_command_text(plain_text))
            else 0
        )
        is_noise = (
            1
            if (
                not is_cmd
                and visibility_scope == "PUBLIC_GROUP"
                and is_local_noise_segments(plain_text, segments)
            )
            else 0
        )

        unpacked_cards, att_specs, reply_to_id, forward_root_id = self._collect_attachment_specs(
            segments, stored_text
        )

        raw_msg_id = _make_id("msg")
        pending_downloads: list[tuple[str, str, str, str, int]] = []
        pending_forwards: list[tuple[str, str]] = []

        try:
            with self.core_db.session() as session:
                is_master_sender = bool(
                    sender_qq_id and self.settings.master_qq_id.strip()
                    and sender_qq_id == self.settings.master_qq_id.strip()
                )
                if sender_qq_id:
                    self._upsert_member_identity(
                        session=session,
                        qq_user_id=sender_qq_id,
                        nickname=nickname or card_snapshot,
                        is_master=is_master_sender,
                        now_iso=now_iso,
                    )

                g_ctx = self._resolve_group_ingest_context(session, group_id)
                profile_id = g_ctx["profile_id"]
                agent_id = g_ctx["agent_id"]
                active_phase = g_ctx["active_phase"]
                project_id = g_ctx["project_id"]

                # 分群差异化入箱策略：公众群默认 0-Token 仅落原始库留审计(DEFERRED)，文件群纯水话不涌入待审箱
                initial_status = "UNPROCESSED"
                if visibility_scope == "PUBLIC_GROUP" and not is_cmd:
                    ingest_mode = g_ctx["inbox_ingest_mode"]
                    if ingest_mode == "FILES_AND_LINKS_ONLY" and not att_specs:
                        initial_status = "IGNORED_NOISE"
                    elif ingest_mode == "RADAR_OR_MANUAL_ONLY":
                        low_text = stored_text.lower()
                        radar_hit = any(kw in low_text for kw in g_ctx["radar_keywords"])
                        if not radar_hit:
                            initial_status = "DEFERRED"

                session.execute(
                    text(
                        """
                        INSERT INTO raw_messages (
                            id, agent_id, profile_id, group_id, project_id, phase,
                            visibility_scope, source_type, onebot_message_id,
                            sender_qq_id, sender_card_snapshot, reply_to_msg_id,
                            forward_root_id, raw_segments_json, unpacked_cards_json,
                            plain_text, msg_timestamp, is_system_command, is_local_noise,
                            status, created_at, updated_at
                        ) VALUES (
                            :id, :agent_id, :profile_id, :group_id, :project_id, :phase,
                            :visibility_scope, :source_type, :onebot_message_id,
                            :sender_qq_id, :card_snap, :reply_to,
                            :fwd_root, :segs_json, :cards_json,
                            :plain_text, :msg_ts, :is_cmd, :is_noise,
                            :status, :now_iso, :now_iso
                        )
                        """
                    ),
                    {
                        "id": raw_msg_id,
                        "agent_id": agent_id,
                        "profile_id": profile_id,
                        "group_id": group_id,
                        "project_id": project_id,
                        "phase": active_phase,
                        "visibility_scope": visibility_scope,
                        "source_type": source_type,
                        "onebot_message_id": onebot_msg_id,
                        "sender_qq_id": sender_qq_id or None,
                        "card_snap": card_snapshot,
                        "reply_to": reply_to_id,
                        "fwd_root": forward_root_id,
                        "segs_json": json.dumps(segments, ensure_ascii=False),
                        "cards_json": json.dumps(unpacked_cards, ensure_ascii=False),
                        "plain_text": stored_text,
                        "msg_ts": msg_ts,
                        "is_cmd": is_cmd,
                        "is_noise": is_noise,
                        "status": initial_status,
                        "now_iso": now_iso,
                    },
                )

                for spec in att_specs:
                    att_id = _make_id("att")
                    norm_url = spec.get("normalized_url")
                    dl_status = str(spec.get("download_status") or "METADATA_ONLY")
                    parse_status = str(spec.get("parse_status") or "UNPARSED")
                    local_rel: str | None = None
                    sha_existing: str | None = None
                    size_bytes = int(spec.get("file_size_bytes") or 0)

                    # 若超过 50MB 上限，直接落元数据为 SKIPPED_TOO_LARGE
                    if dl_status == "PENDING" and size_bytes > self.settings.max_attachment_bytes:
                        dl_status = "SKIPPED_TOO_LARGE"
                    elif (
                        dl_status == "PENDING"
                        and visibility_scope == "PUBLIC_GROUP"
                        and not is_master_sender
                        and not g_ctx["allow_stranger_file_download"]
                        and (
                            g_ctx["group_type"] == "PUBLIC_OPERATION"
                            or spec["attachment_type"] == "DOCUMENT"
                        )
                    ):
                        # 公众群禁止自动下载陌生人大附件；文件群非主人上传仅 0-Token 存目录元数据
                        dl_status = "METADATA_ONLY"
                    elif norm_url:
                        dup = session.execute(
                            text(
                                "SELECT sha256_hash, local_rel_path, file_size_bytes, download_status "
                                "FROM raw_attachments WHERE normalized_url = :u AND download_status = 'DOWNLOADED' "
                                "LIMIT 1"
                            ),
                            {"u": norm_url},
                        ).mappings().first()
                        if dup:
                            dl_status = "DOWNLOADED"
                            sha_existing = dup["sha256_hash"]
                            local_rel = dup["local_rel_path"]
                            size_bytes = int(dup["file_size_bytes"] or size_bytes)

                    session.execute(
                        text(
                            """
                            INSERT INTO raw_attachments (
                                id, raw_message_id, agent_id, profile_id, group_id,
                                project_id, phase, visibility_scope, attachment_type,
                                sha256_hash, normalized_url, original_filename,
                                mime_type, file_size_bytes, local_rel_path,
                                download_status, parse_status, extracted_text_md,
                                created_at, updated_at
                            ) VALUES (
                                :id, :msg_id, :agent_id, :profile_id, :group_id,
                                :project_id, :phase, :visibility_scope, :att_type,
                                :sha256, :norm_url, :orig_name,
                                :mime, :size_bytes, :local_rel,
                                :dl_status, :parse_status, :extracted_md,
                                :now_iso, :now_iso
                            )
                            """
                        ),
                        {
                            "id": att_id,
                            "msg_id": raw_msg_id,
                            "agent_id": agent_id,
                            "profile_id": profile_id,
                            "group_id": group_id,
                            "project_id": project_id,
                            "phase": active_phase,
                            "visibility_scope": visibility_scope,
                            "att_type": spec["attachment_type"],
                            "sha256": sha_existing,
                            "norm_url": norm_url,
                            "orig_name": spec.get("original_filename", ""),
                            "mime": spec.get("mime_type", ""),
                            "size_bytes": size_bytes,
                            "local_rel": local_rel,
                            "dl_status": dl_status,
                            "parse_status": parse_status,
                            "extracted_md": spec.get("extracted_text_md"),
                            "now_iso": now_iso,
                        },
                    )

                    if dl_status == "PENDING":
                        pending_downloads.append(
                            (
                                att_id,
                                str(spec.get("source_url") or ""),
                                str(spec.get("file_ref") or ""),
                                str(spec.get("original_filename") or "attachment.bin"),
                                size_bytes,
                            )
                        )
                    if (
                        spec["attachment_type"] == "FORWARD_BUNDLE"
                        and not spec.get("extracted_text_md")
                        and spec.get("file_ref")
                    ):
                        pending_forwards.append((att_id, str(spec["file_ref"])))

                if visibility_scope == "PUBLIC_GROUP" and onebot_msg_id:
                    session.execute(
                        text(
                            """
                            UPDATE group_profiles
                            SET last_backfill_msg_id = :msg_id,
                                last_backfill_time = MAX(COALESCE(last_backfill_time, 0), :msg_ts),
                                updated_at = :now_iso
                            WHERE id = :pid
                            """
                        ),
                        {
                            "msg_id": onebot_msg_id,
                            "msg_ts": msg_ts,
                            "now_iso": now_iso,
                            "pid": profile_id,
                        },
                    )
        except IntegrityError:
            return {
                "accepted": False,
                "reason": "duplicate",
                "onebot_message_id": onebot_msg_id,
            }

        if schedule_downloads:
            try:
                asyncio.get_running_loop()
                for att_id, src_url, file_ref, fname, decl_size in pending_downloads:
                    self._spawn_bg_task(
                        self._download_attachment_task(att_id, src_url, file_ref, fname, decl_size)
                    )
                for att_id, fwd_id in pending_forwards:
                    self._spawn_bg_task(self._resolve_forward_bundle_task(att_id, fwd_id))
            except RuntimeError:
                pass

        return {
            "accepted": True,
            "raw_message_id": raw_msg_id,
            "visibility_scope": visibility_scope,
            "initial_status": initial_status,
            "attachment_count": len(att_specs),
            "is_system_command": bool(is_cmd),
            "is_local_noise": bool(is_noise),
        }

    async def _download_attachment_task(
        self,
        att_id: str,
        source_url: str,
        file_ref: str,
        original_filename: str,
        declared_size: int,
    ) -> None:
        """在事务锁外流式下载附件并基于 SHA-256 物理去重回填状态。"""
        max_bytes = self.settings.max_attachment_bytes
        if declared_size > max_bytes:
            self._update_attachment_status(att_id, "SKIPPED_TOO_LARGE", size_bytes=declared_size)
            return

        async with self._download_semaphore:
            save_res: StreamSaveResult | None = None
            err_msg: str | None = None

            if source_url:
                try:
                    save_res = await self._stream_http_download(source_url, original_filename, max_bytes)
                except (httpx.HTTPError, OSError, ValueError) as exc:
                    err_msg = str(exc)

            if save_res is None and self.onebot and self.onebot.connected and file_ref:
                try:
                    info = await self.onebot.get_image(file_ref)
                    b64_data = info.get("base64")
                    fallback_url = str(info.get("url") or "").strip()
                    if isinstance(b64_data, str) and b64_data:
                        raw_bytes = base64.b64decode(b64_data)
                        save_res = await stream_save_bytes_to_vault(
                            _iter_single_bytes(raw_bytes),
                            original_filename,
                            self.settings.raw_attachments_dir,
                            max_bytes,
                        )
                    elif fallback_url:
                        save_res = await self._stream_http_download(
                            fallback_url, original_filename, max_bytes
                        )
                except (OneBotAPIError, httpx.HTTPError, OSError, ValueError) as exc:
                    err_msg = str(exc)

            if save_res is None:
                self._update_attachment_status(
                    att_id, "FAILED", parse_error=err_msg or "无法获取有效下载源"
                )
                return

            if save_res.status == "SKIPPED_TOO_LARGE":
                self._update_attachment_status(
                    att_id, "SKIPPED_TOO_LARGE", size_bytes=save_res.size_bytes
                )
                return

            self._finalize_downloaded_attachment(
                att_id=att_id,
                sha256_hex=save_res.sha256_hash or "",
                size_bytes=save_res.size_bytes,
                candidate_rel_path=save_res.local_rel_path or "",
            )

    async def _stream_http_download(
        self, url: str, original_filename: str, max_bytes: int
    ) -> StreamSaveResult:
        async with self._http_client_factory() as client, client.stream("GET", url) as resp:
            resp.raise_for_status()
            content_len = resp.headers.get("content-length")
            if content_len and content_len.isdigit() and int(content_len) > max_bytes:
                return StreamSaveResult(
                    status="SKIPPED_TOO_LARGE",
                    size_bytes=int(content_len),
                    sha256_hash=None,
                    local_rel_path=None,
                )
            return await stream_save_bytes_to_vault(
                resp.aiter_bytes(65536),
                original_filename,
                self.settings.raw_attachments_dir,
                max_bytes,
            )

    def _update_attachment_status(
        self,
        att_id: str,
        download_status: str,
        size_bytes: int | None = None,
        parse_error: str | None = None,
    ) -> None:
        now_iso = _now_cst_iso()
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    UPDATE raw_attachments
                    SET download_status = :dl_status,
                        file_size_bytes = COALESCE(:size_bytes, file_size_bytes),
                        parse_error = COALESCE(:parse_err, parse_error),
                        updated_at = :now_iso
                    WHERE id = :id
                    """
                ),
                {
                    "id": att_id,
                    "dl_status": download_status,
                    "size_bytes": size_bytes,
                    "parse_err": parse_error,
                    "now_iso": now_iso,
                },
            )

    def _finalize_downloaded_attachment(
        self,
        att_id: str,
        sha256_hex: str,
        size_bytes: int,
        candidate_rel_path: str,
    ) -> None:
        now_iso = _now_cst_iso()
        with self.core_db.session() as session:
            existing = session.execute(
                text(
                    "SELECT local_rel_path FROM raw_attachments "
                    "WHERE sha256_hash = :sha AND download_status = 'DOWNLOADED' AND id != :id LIMIT 1"
                ),
                {"sha": sha256_hex, "id": att_id},
            ).mappings().first()

            final_rel = str(existing["local_rel_path"]) if existing and existing["local_rel_path"] else candidate_rel_path
            session.execute(
                text(
                    """
                    UPDATE raw_attachments
                    SET download_status = 'DOWNLOADED',
                        sha256_hash = :sha,
                        file_size_bytes = :size_bytes,
                        local_rel_path = :rel_path,
                        updated_at = :now_iso
                    WHERE id = :id
                    """
                ),
                {
                    "id": att_id,
                    "sha": sha256_hex,
                    "size_bytes": size_bytes,
                    "rel_path": final_rel,
                    "now_iso": now_iso,
                },
            )
        if existing and existing["local_rel_path"] and existing["local_rel_path"] != candidate_rel_path:
            redundant = self.settings.raw_attachments_dir / candidate_rel_path
            redundant.unlink(missing_ok=True)

    async def _resolve_forward_bundle_task(self, att_id: str, forward_id: str) -> None:
        if not self.onebot or not self.onebot.connected:
            return
        try:
            nodes = await self.onebot.get_forward_msg(forward_id)
            preview = _extract_forward_preview_text(nodes)
            if not preview:
                return
            now_iso = _now_cst_iso()
            with self.core_db.session() as session:
                session.execute(
                    text(
                        """
                        UPDATE raw_attachments
                        SET extracted_text_md = :preview,
                            parse_status = 'PARSED',
                            updated_at = :now_iso
                        WHERE id = :id
                        """
                    ),
                    {"id": att_id, "preview": preview, "now_iso": now_iso},
                )
        except (OneBotAPIError, ValueError, RuntimeError) as exc:
            logger.warning("展开合并转发 %s 失败: %s", forward_id, exc)

    def _list_backfill_targets(self, explicit_group_id: str | None = None) -> list[str]:
        if explicit_group_id and explicit_group_id.strip():
            return [explicit_group_id.strip()]
        targets = list(self.settings.resolved_target_group_ids())
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    "SELECT qq_group_id FROM group_profiles "
                    "WHERE id != 'GLOBAL_OWNER' AND COALESCE(qq_group_id, '') != 'GLOBAL_OWNER' "
                    "AND qq_group_id IS NOT NULL AND TRIM(qq_group_id) != ''"
                )
            ).scalars().all()
        for r in rows:
            g = str(r).strip()
            if g and g not in targets:
                targets.append(g)
        return targets

    async def run_backfill(self, group_id: str | None = None) -> dict[str, Any]:
        """启动/重连断点补拉历史群消息并自检机器人群管理员角色（支持多群）。"""
        async with self._backfill_lock:
            now_iso = _now_cst_iso()
            targets = self._list_backfill_targets(group_id)
            if not self.onebot or not self.onebot.connected or not targets:
                self.backfill_status.update(
                    {
                        "last_run_at": now_iso,
                        "last_result": "SKIPPED_OFFLINE",
                    }
                )
                return self.backfill_status

            total_fetched = 0
            total_inserted = 0
            total_duplicated = 0
            any_failed = False
            any_gap_warn = False
            gap_msgs: list[str] = []

            for target_gid in targets:
                res = await self._run_backfill_for_group(target_gid, now_iso=now_iso)
                total_fetched += res["fetched"]
                total_inserted += res["inserted"]
                total_duplicated += res["duplicated"]
                if res["history_failed"]:
                    any_failed = True
                if res["gap_warn"]:
                    any_gap_warn = True
                    gap_msgs.append(res["gap_msg"])

            self.backfill_status = {
                "last_run_at": now_iso,
                "last_result": "FAILED_WITH_WARNING" if any_failed else "COMPLETED",
                "fetched_count": total_fetched,
                "inserted_count": total_inserted,
                "duplicate_count": total_duplicated,
                "gap_warning": any_gap_warn,
                "gap_warning_message": gap_msgs[0] if gap_msgs else "",
                "groups_checked": targets,
            }
            return self.backfill_status

    async def _run_backfill_for_group(self, group_id: str, *, now_iso: str) -> dict[str, Any]:
        assert self.onebot is not None
        with self.core_db.session() as session:
            g_ctx = self._resolve_group_ingest_context(session, group_id)
            pid = g_ctx["profile_id"]
            prof = session.execute(
                text("SELECT last_backfill_time FROM group_profiles WHERE id = :pid"),
                {"pid": pid},
            ).mappings().first()
            last_ts = int(prof["last_backfill_time"]) if prof and prof["last_backfill_time"] else None

        # 1. 查询机器人在目标群的管理角色（含掉线缺口校验基准）
        bot_qq = self.onebot.bot_qq_id or self.settings.bot_qq_account.strip()
        if bot_qq:
            try:
                member_info = await self.onebot.get_group_member_info(group_id, bot_qq)
                raw_role = str(member_info.get("role", "member")).upper()
                mapped_role = raw_role if raw_role in ("OWNER", "ADMIN", "MEMBER") else "UNKNOWN"
                with self.core_db.session() as session:
                    session.execute(
                        text(
                            "UPDATE group_profiles SET bot_group_role = :role, updated_at = :now_iso "
                            "WHERE id = :pid"
                        ),
                        {"role": mapped_role, "now_iso": now_iso, "pid": pid},
                    )
            except OneBotAPIError as exc:
                logger.warning("查询群管理员权限失败 group=%s: %s", group_id, exc)

        fetched = 0
        inserted = 0
        duplicated = 0
        cursor_seq: str | int | None = None
        history_failed = False
        gap_warn = False
        gap_msg = ""

        try:
            for _ in range(max(1, self.settings.backfill_max_batches)):
                batch = await self.onebot.get_group_msg_history(
                    group_id=group_id,
                    message_seq=cursor_seq,
                    count=20,
                )
                if not batch:
                    break

                fetched += len(batch)
                batch_inserted = 0
                oldest_seq_in_batch: str | None = None
                oldest_ts_in_batch: int | None = None

                for raw_msg in batch:
                    msg_payload = dict(raw_msg)
                    msg_payload.setdefault("post_type", "message")
                    msg_payload.setdefault("message_type", "group")
                    msg_payload.setdefault("group_id", group_id)
                    res = self.ingest_message_event(msg_payload, source_type_override="BACKFILL")
                    if res.get("accepted"):
                        inserted += 1
                        batch_inserted += 1
                    elif res.get("reason") == "duplicate":
                        duplicated += 1

                    seq_candidate = raw_msg.get("message_seq") or raw_msg.get("message_id")
                    ts_val = int(raw_msg.get("time") or 0)
                    if oldest_ts_in_batch is None or (ts_val and ts_val < oldest_ts_in_batch):
                        oldest_ts_in_batch = ts_val
                        if seq_candidate is not None:
                            oldest_seq_in_batch = str(seq_candidate)

                if last_ts and oldest_ts_in_batch and oldest_ts_in_batch <= last_ts:
                    break
                if batch_inserted == 0 or not oldest_seq_in_batch or oldest_seq_in_batch == cursor_seq:
                    break
                cursor_seq = oldest_seq_in_batch
        except OneBotAPIError as exc:
            history_failed = True
            logger.warning("断点补拉调用受限 group=%s: %s", group_id, exc)

        if last_ts is not None:
            offline_sec = int(time.time()) - last_ts
            if offline_sec > self.settings.backfill_gap_warn_minutes * 60 and (
                history_failed or fetched == 0
            ):
                gap_warn = True
                gap_msg = (
                    "停机时段历史消息补拉为空或受协议端限制，可能存在记录缺口；"
                    "可从 PC 端 QQ 导出聊天记录并在后台上传补录。"
                )

        return {
            "group_id": group_id,
            "fetched": fetched,
            "inserted": inserted,
            "duplicated": duplicated,
            "history_failed": history_failed,
            "gap_warn": gap_warn,
            "gap_msg": gap_msg,
        }

    async def scan_group_files(self, group_id: str | None = None) -> dict[str, Any]:
        """0-Token 扫描存量群文件根目录与子文件夹元数据入待审箱（绝不自动下载）。"""
        group_id = str(group_id or "").strip() or self.settings.target_group_id.strip()
        if not self.onebot or not self.onebot.connected or not group_id:
            raise OneBotAPIError("OneBot 未连接或未配置目标群号")

        root_data = await self.onebot.get_group_root_files(group_id)
        collected_files: list[dict[str, Any]] = []
        folder_queue: list[str] = []
        visited_folders: set[str] = set()

        def _collect_from_payload(payload: dict[str, Any], folder_prefix: str = "") -> None:
            for f in payload.get("files", []) or []:
                if isinstance(f, dict):
                    item = dict(f)
                    item["_folder_prefix"] = folder_prefix
                    collected_files.append(item)
            for folder in payload.get("folders", []) or []:
                if isinstance(folder, dict) and folder.get("folder_id"):
                    fid = str(folder["folder_id"])
                    if fid not in visited_folders:
                        folder_queue.append(fid)

        _collect_from_payload(root_data)
        max_folders = 30
        while folder_queue and len(visited_folders) < max_folders:
            fid = folder_queue.pop(0)
            visited_folders.add(fid)
            sub_data = await self.onebot.get_group_files_by_folder(group_id, fid)
            _collect_from_payload(sub_data, folder_prefix=fid)

        now_iso = _now_cst_iso()
        added = 0
        skipped_dup = 0
        with self.core_db.session() as session:
            g_ctx = self._resolve_group_ingest_context(session, group_id)
            profile_id = g_ctx["profile_id"]
            agent_id = g_ctx["agent_id"]
            active_phase = g_ctx["active_phase"]
            project_id = g_ctx["project_id"]

            for f in collected_files:
                file_id = str(f.get("file_id") or "").strip()
                fname = str(f.get("file_name") or f.get("name") or "unknown_file").strip()
                fsize = int(f.get("file_size") or f.get("size") or 0)
                norm_key = f"qqgroupfile://{group_id}/{file_id}" if file_id else f"qqgroupfile://{group_id}/{fname}:{fsize}"

                exists = session.execute(
                    text("SELECT id FROM raw_attachments WHERE normalized_url = :u LIMIT 1"),
                    {"u": norm_key},
                ).first()
                if exists:
                    skipped_dup += 1
                    continue

                dl_status = (
                    "SKIPPED_TOO_LARGE"
                    if fsize > self.settings.max_attachment_bytes
                    else "METADATA_ONLY"
                )
                session.execute(
                    text(
                        """
                        INSERT INTO raw_attachments (
                            id, raw_message_id, agent_id, profile_id, group_id,
                            project_id, phase, visibility_scope, attachment_type,
                            normalized_url, original_filename, file_size_bytes,
                            download_status, parse_status, created_at, updated_at
                        ) VALUES (
                            :id, NULL, :agent_id, :profile_id, :group_id,
                            :project_id, :phase, 'PUBLIC_GROUP', 'DOCUMENT',
                            :norm_key, :fname, :fsize,
                            :dl_status, 'UNPARSED', :now_iso, :now_iso
                        )
                        """
                    ),
                    {
                        "id": _make_id("att"),
                        "agent_id": agent_id,
                        "profile_id": profile_id,
                        "group_id": group_id,
                        "project_id": project_id,
                        "phase": active_phase,
                        "norm_key": norm_key,
                        "fname": fname,
                        "fsize": fsize,
                        "dl_status": dl_status,
                        "now_iso": now_iso,
                    },
                )
                added += 1

        return {
            "group_id": group_id,
            "scanned_total": len(collected_files),
            "added": added,
            "skipped_duplicate": skipped_dup,
            "folders_visited": len(visited_folders),
        }

    def create_manual_note(
        self, title: str, content: str, visibility_scope: str = "PRIVATE_OWNER"
    ) -> dict[str, Any]:
        """Web 后台手工新建笔记进入待审箱（0-Token）。"""
        now_iso = _now_cst_iso()
        msg_id = _make_id("note")
        combined = f"{title.strip()}\n\n{content.strip()}".strip() if title.strip() else content.strip()
        segments = [{"type": "text", "data": {"text": combined}}]
        cards, att_specs, _, _ = self._collect_attachment_specs(segments, combined)

        with self.core_db.session() as session:
            profile_row = session.execute(
                text("SELECT active_phase, project_id FROM group_profiles WHERE id = :pid"),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()
            active_phase = str(profile_row["active_phase"]) if profile_row else "INCUBATION"
            project_id = str(profile_row["project_id"]) if profile_row else "proj_default"
            group_id = (
                self.settings.target_group_id.strip()
                if visibility_scope == "PUBLIC_GROUP"
                else ""
            )

            session.execute(
                text(
                    """
                    INSERT INTO raw_messages (
                        id, agent_id, profile_id, group_id, project_id, phase,
                        visibility_scope, source_type, onebot_message_id,
                        sender_qq_id, sender_card_snapshot, raw_segments_json,
                        unpacked_cards_json, plain_text, msg_timestamp,
                        status, created_at, updated_at
                    ) VALUES (
                        :id, :agent_id, :profile_id, :group_id, :project_id, :phase,
                        :scope, 'WEB_NOTE', NULL,
                        NULL, 'Web管理员', :segs_json,
                        :cards_json, :plain_text, :msg_ts,
                        'UNPROCESSED', :now_iso, :now_iso
                    )
                    """
                ),
                {
                    "id": msg_id,
                    "agent_id": DEFAULT_AGENT_ID,
                    "profile_id": DEFAULT_PROFILE_ID,
                    "group_id": group_id,
                    "project_id": project_id,
                    "phase": active_phase,
                    "scope": visibility_scope,
                    "segs_json": json.dumps(segments, ensure_ascii=False),
                    "cards_json": json.dumps(cards, ensure_ascii=False),
                    "plain_text": combined,
                    "msg_ts": int(time.time()),
                    "now_iso": now_iso,
                },
            )
            for spec in att_specs:
                session.execute(
                    text(
                        """
                        INSERT INTO raw_attachments (
                            id, raw_message_id, agent_id, profile_id, group_id,
                            project_id, phase, visibility_scope, attachment_type,
                            normalized_url, original_filename, download_status,
                            parse_status, created_at, updated_at
                        ) VALUES (
                            :id, :msg_id, :agent_id, :profile_id, :group_id,
                            :project_id, :phase, :scope, :att_type,
                            :norm_url, :orig_name, 'METADATA_ONLY',
                            'UNPARSED', :now_iso, :now_iso
                        )
                        """
                    ),
                    {
                        "id": _make_id("att"),
                        "msg_id": msg_id,
                        "agent_id": DEFAULT_AGENT_ID,
                        "profile_id": DEFAULT_PROFILE_ID,
                        "group_id": group_id,
                        "project_id": project_id,
                        "phase": active_phase,
                        "scope": visibility_scope,
                        "att_type": spec["attachment_type"],
                        "norm_url": spec.get("normalized_url"),
                        "orig_name": spec.get("original_filename", ""),
                        "now_iso": now_iso,
                    },
                )

        return {"raw_message_id": msg_id, "visibility_scope": visibility_scope}

    def create_backflow_note(
        self,
        *,
        title: str,
        content: str,
        visibility_scope: str = "PRIVATE_OWNER",
        source_type: str = "WEB_NOTE",
        sender_qq_id: str | None = None,
        sender_card_snapshot: str = "灵感创作回流",
        onebot_message_id: str | None = None,
        reply_to_msg_id: str | None = None,
        suggestion_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """0-Token 将多卡创作成果或私聊回复一键回流至 raw_messages 待审箱（零 DDL 变更）。"""
        if source_type not in ("WEB_NOTE", "QQ_PRIVATE"):
            raise ValueError(f"非法回流 source_type: {source_type}")
        if visibility_scope not in ("PUBLIC_GROUP", "PRIVATE_OWNER"):
            raise ValueError(f"非法 visibility_scope: {visibility_scope}")
        if source_type == "QQ_PRIVATE":
            visibility_scope = "PRIVATE_OWNER"

        cleaned_content = content.strip()
        cleaned_title = title.strip()
        if not cleaned_content and not cleaned_title:
            raise ValueError("回流内容不能为空")

        combined = (
            f"{cleaned_title}\n\n{cleaned_content}".strip()
            if cleaned_title
            else cleaned_content
        )
        segments = [{"type": "text", "data": {"text": combined}}]
        cards, att_specs, _, _ = self._collect_attachment_specs(segments, combined)
        now_iso = _now_cst_iso()
        msg_id = _make_id("bflow")
        group_id = (
            self.settings.target_group_id.strip()
            if visibility_scope == "PUBLIC_GROUP"
            else ""
        )
        ob_mid = str(onebot_message_id or "").strip() or None
        sugg_json = (
            json.dumps(suggestion_meta, ensure_ascii=False)
            if suggestion_meta is not None
            else None
        )

        try:
            with self.core_db.session() as session:
                cleaned_sender_qq = str(sender_qq_id).strip() if sender_qq_id else ""
                if cleaned_sender_qq:
                    self._upsert_member_identity(
                        session=session,
                        qq_user_id=cleaned_sender_qq,
                        nickname=sender_card_snapshot.strip() or cleaned_sender_qq,
                        is_master=(cleaned_sender_qq == self.settings.master_qq_id.strip()),
                        now_iso=now_iso,
                    )

                profile_row = session.execute(
                    text("SELECT active_phase, project_id FROM group_profiles WHERE id = :pid"),
                    {"pid": DEFAULT_PROFILE_ID},
                ).mappings().first()
                active_phase = str(profile_row["active_phase"]) if profile_row else "INCUBATION"
                project_id = str(profile_row["project_id"]) if profile_row else "proj_default"

                session.execute(
                    text(
                        """
                        INSERT INTO raw_messages (
                            id, agent_id, profile_id, group_id, project_id, phase,
                            visibility_scope, source_type, onebot_message_id,
                            sender_qq_id, sender_card_snapshot, reply_to_msg_id,
                            raw_segments_json, unpacked_cards_json, plain_text,
                            msg_timestamp, screen_suggestion_json, status, created_at, updated_at
                        ) VALUES (
                            :id, :agent_id, :profile_id, :group_id, :project_id, :phase,
                            :scope, :src_type, :ob_mid,
                            :sender_qq, :card_snap, :reply_to,
                            :segs_json, :cards_json, :plain_text,
                            :msg_ts, :sugg_json, 'UNPROCESSED', :now_iso, :now_iso
                        )
                        """
                    ),
                    {
                        "id": msg_id,
                        "agent_id": DEFAULT_AGENT_ID,
                        "profile_id": DEFAULT_PROFILE_ID,
                        "group_id": group_id,
                        "project_id": project_id,
                        "phase": active_phase,
                        "scope": visibility_scope,
                        "src_type": source_type,
                        "ob_mid": ob_mid,
                        "sender_qq": str(sender_qq_id).strip() if sender_qq_id else None,
                        "card_snap": sender_card_snapshot.strip() or "灵感创作回流",
                        "reply_to": str(reply_to_msg_id).strip() if reply_to_msg_id else None,
                        "segs_json": json.dumps(segments, ensure_ascii=False),
                        "cards_json": json.dumps(cards, ensure_ascii=False),
                        "plain_text": combined,
                        "msg_ts": int(time.time()),
                        "sugg_json": sugg_json,
                        "now_iso": now_iso,
                    },
                )
                for spec in att_specs:
                    session.execute(
                        text(
                            """
                            INSERT INTO raw_attachments (
                                id, raw_message_id, agent_id, profile_id, group_id,
                                project_id, phase, visibility_scope, attachment_type,
                                normalized_url, original_filename, download_status,
                                parse_status, created_at, updated_at
                            ) VALUES (
                                :id, :msg_id, :agent_id, :profile_id, :group_id,
                                :project_id, :phase, :scope, :att_type,
                                :norm_url, :orig_name, 'METADATA_ONLY',
                                'UNPARSED', :now_iso, :now_iso
                            )
                            """
                        ),
                        {
                            "id": _make_id("att"),
                            "msg_id": msg_id,
                            "agent_id": DEFAULT_AGENT_ID,
                            "profile_id": DEFAULT_PROFILE_ID,
                            "group_id": group_id,
                            "project_id": project_id,
                            "phase": active_phase,
                            "scope": visibility_scope,
                            "att_type": spec["attachment_type"],
                            "norm_url": spec.get("normalized_url"),
                            "orig_name": spec.get("original_filename", ""),
                            "now_iso": now_iso,
                        },
                    )
        except IntegrityError:
            return {
                "raw_message_id": None,
                "visibility_scope": visibility_scope,
                "source_type": source_type,
                "duplicate": True,
            }

        return {
            "raw_message_id": msg_id,
            "visibility_scope": visibility_scope,
            "source_type": source_type,
            "status": "UNPROCESSED",
            "duplicate": False,
        }

    async def ingest_uploaded_file(
        self,
        chunks: AsyncIterator[bytes],
        filename: str,
        mime_type: str,
        visibility_scope: str = "PRIVATE_OWNER",
        note: str = "",
    ) -> dict[str, Any]:
        """Web 后台手工上传历史文档（<=50MB 流式落盘 + SHA-256 去重）。"""
        save_res = await stream_save_bytes_to_vault(
            chunks=chunks,
            original_filename=filename,
            raw_attachments_dir=self.settings.raw_attachments_dir,
            max_bytes=self.settings.max_attachment_bytes,
        )
        if save_res.status == "SKIPPED_TOO_LARGE":
            raise ValueError(
                f"上传文件超出最大限制 ({self.settings.max_attachment_mb}MB)"
            )

        now_iso = _now_cst_iso()
        msg_id = _make_id("upl")
        att_id = _make_id("att")
        sha_hex = save_res.sha256_hash or ""
        candidate_rel = save_res.local_rel_path or ""
        att_type = "IMAGE" if mime_type.startswith("image/") else "DOCUMENT"

        with self.core_db.session() as session:
            profile_row = session.execute(
                text("SELECT active_phase, project_id FROM group_profiles WHERE id = :pid"),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()
            active_phase = str(profile_row["active_phase"]) if profile_row else "INCUBATION"
            project_id = str(profile_row["project_id"]) if profile_row else "proj_default"
            group_id = (
                self.settings.target_group_id.strip()
                if visibility_scope == "PUBLIC_GROUP"
                else ""
            )

            existing = session.execute(
                text(
                    "SELECT local_rel_path FROM raw_attachments "
                    "WHERE sha256_hash = :sha AND download_status = 'DOWNLOADED' LIMIT 1"
                ),
                {"sha": sha_hex},
            ).mappings().first()
            final_rel = str(existing["local_rel_path"]) if existing and existing["local_rel_path"] else candidate_rel

            plain_text = note.strip() or f"[手工上传文件] {filename}"
            session.execute(
                text(
                    """
                    INSERT INTO raw_messages (
                        id, agent_id, profile_id, group_id, project_id, phase,
                        visibility_scope, source_type, onebot_message_id,
                        sender_qq_id, sender_card_snapshot, raw_segments_json,
                        plain_text, msg_timestamp, status, created_at, updated_at
                    ) VALUES (
                        :id, :agent_id, :profile_id, :group_id, :project_id, :phase,
                        :scope, 'WEB_UPLOAD', NULL,
                        NULL, 'Web上传', '[]',
                        :plain_text, :msg_ts, 'UNPROCESSED', :now_iso, :now_iso
                    )
                    """
                ),
                {
                    "id": msg_id,
                    "agent_id": DEFAULT_AGENT_ID,
                    "profile_id": DEFAULT_PROFILE_ID,
                    "group_id": group_id,
                    "project_id": project_id,
                    "phase": active_phase,
                    "scope": visibility_scope,
                    "plain_text": plain_text,
                    "msg_ts": int(time.time()),
                    "now_iso": now_iso,
                },
            )
            session.execute(
                text(
                    """
                    INSERT INTO raw_attachments (
                        id, raw_message_id, agent_id, profile_id, group_id,
                        project_id, phase, visibility_scope, attachment_type,
                        sha256_hash, original_filename, mime_type, file_size_bytes,
                        local_rel_path, download_status, parse_status,
                        created_at, updated_at
                    ) VALUES (
                        :id, :msg_id, :agent_id, :profile_id, :group_id,
                        :project_id, :phase, :scope, :att_type,
                        :sha, :fname, :mime, :size_bytes,
                        :rel_path, 'DOWNLOADED', 'UNPARSED',
                        :now_iso, :now_iso
                    )
                    """
                ),
                {
                    "id": att_id,
                    "msg_id": msg_id,
                    "agent_id": DEFAULT_AGENT_ID,
                    "profile_id": DEFAULT_PROFILE_ID,
                    "group_id": group_id,
                    "project_id": project_id,
                    "phase": active_phase,
                    "scope": visibility_scope,
                    "att_type": att_type,
                    "sha": sha_hex,
                    "fname": _safe_filename(filename),
                    "mime": mime_type,
                    "size_bytes": save_res.size_bytes,
                    "rel_path": final_rel,
                    "now_iso": now_iso,
                },
            )

        if existing and existing["local_rel_path"] and existing["local_rel_path"] != candidate_rel:
            (self.settings.raw_attachments_dir / candidate_rel).unlink(missing_ok=True)

        return {
            "raw_message_id": msg_id,
            "attachment_id": att_id,
            "sha256_hash": sha_hex,
            "size_bytes": save_res.size_bytes,
            "local_rel_path": final_rel,
            "deduplicated": bool(existing),
        }
