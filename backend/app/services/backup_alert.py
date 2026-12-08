"""在线 SQLite 安全热备、协议掉线备用告警与 0-Token 待审简报服务（严禁 import LLM）。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import smtplib
import sqlite3
import time
import zipfile
from datetime import UTC, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager

logger = logging.getLogger(__name__)
_CST = timedelta(hours=8)
_BACKUP_FILENAME_RE = re.compile(r"^dafeiyu_backup_\d{8}_\d{6}\.zip$")
_FORBIDDEN_SECRET_PATTERNS = (".env", ".pem", ".key", "id_rsa")


def _now_cst() -> datetime:
    return datetime.now(UTC) + _CST


def _sqlite_online_backup(src_path: Path, dst_path: Path) -> None:
    """使用 SQLite 原生 online backup API 热备，确保 WAL 事务完整一致性。"""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(src_path, timeout=30.0)
    dst_conn = sqlite3.connect(dst_path, timeout=30.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class BackupAndAlertService:
    """管理每日滚动热备打包（与密钥严格分轨）、掉线备用通知与 0-Token 简报。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        settings: Settings,
        onebot: OneBotV11Adapter | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.onebot = onebot
        self._last_alert_monotonic: float = 0.0
        self._alert_cooldown_sec: float = 900.0
        self.last_backup_info: dict[str, Any] | None = None

    def _run_online_backup_sync(self) -> dict[str, Any]:
        now = _now_cst()
        ts_tag = now.strftime("%Y%m%d_%H%M%S")
        backups_dir = self.settings.backups_dir
        backups_dir.mkdir(parents=True, exist_ok=True)

        staging_dir = backups_dir / f".staging_{ts_tag}_{int(time.time() * 1000) % 1000}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        zip_name = f"dafeiyu_backup_{ts_tag}.zip"
        zip_path = backups_dir / zip_name

        included_dbs: list[str] = []
        manifest_files: dict[str, str] = {}

        try:
            # 1. 热备三大物理 SQLite 库（若存在）
            for db_name in ("core.db", "kb_public_vec.db", "kb_private_vec.db"):
                src = self.settings.db_dir / db_name
                if src.exists():
                    dst = staging_dir / "db" / db_name
                    _sqlite_online_backup(src, dst)
                    included_dbs.append(db_name)
                    manifest_files[f"db/{db_name}"] = _sha256_file(dst)

            # 2. 复制 markdown_vault（严格拦截任何密钥类文件）
            vault_dir = self.settings.markdown_vault_dir
            if vault_dir.exists():
                for file_path in vault_dir.rglob("*"):
                    if not file_path.is_file():
                        continue
                    lower_name = file_path.name.lower()
                    if any(pat in lower_name for pat in _FORBIDDEN_SECRET_PATTERNS):
                        continue
                    rel = file_path.relative_to(vault_dir)
                    dst = staging_dir / "markdown_vault" / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(file_path, dst)
                    manifest_files[f"markdown_vault/{rel.as_posix()}"] = _sha256_file(dst)

            # 3. 写入脱敏清单文件
            manifest = {
                "version": self.settings.app_version,
                "created_at": now.isoformat(timespec="seconds"),
                "included_dbs": included_dbs,
                "files": manifest_files,
            }
            manifest_path = staging_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            # 4. 打包压缩（再次物理过滤，杜绝任何 .env 进入备份包）
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for item in sorted(staging_dir.rglob("*")):
                    if not item.is_file():
                        continue
                    lower_name = item.name.lower()
                    if any(pat in lower_name for pat in _FORBIDDEN_SECRET_PATTERNS):
                        continue
                    zf.write(item, arcname=item.relative_to(staging_dir).as_posix())
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

        self._prune_old_backups(backups_dir)
        info = {
            "filename": zip_name,
            "size_bytes": zip_path.stat().st_size,
            "created_at": now.isoformat(timespec="seconds"),
            "included_dbs": included_dbs,
        }
        self.last_backup_info = info
        return info

    def _prune_old_backups(self, backups_dir: Path) -> None:
        retain = max(1, int(self.settings.backup_retain_count))
        zips = sorted(
            [p for p in backups_dir.iterdir() if p.is_file() and _BACKUP_FILENAME_RE.match(p.name)],
            key=lambda p: p.name,
            reverse=True,
        )
        for obsolete in zips[retain:]:
            obsolete.unlink(missing_ok=True)

    async def run_online_backup(self) -> dict[str, Any]:
        """异步触发 SQLite 在线备份打包。"""
        return await asyncio.to_thread(self._run_online_backup_sync)

    def list_backups(self) -> list[dict[str, Any]]:
        """列出本地有效备份包。"""
        backups_dir = self.settings.backups_dir
        if not backups_dir.exists():
            return []
        items = [
            p for p in backups_dir.iterdir() if p.is_file() and _BACKUP_FILENAME_RE.match(p.name)
        ]
        items.sort(key=lambda p: p.name, reverse=True)
        return [
            {
                "filename": p.name,
                "size_bytes": p.stat().st_size,
                "modified_at": datetime.fromtimestamp(
                    p.stat().st_mtime, tz=timezone(_CST)
                ).isoformat(),
            }
            for p in items
        ]

    def resolve_backup_file(self, filename: str) -> Path | None:
        """安全校验备份文件名并解析路径，彻底防止路径穿越。"""
        if not _BACKUP_FILENAME_RE.match(filename):
            return None
        candidate = (self.settings.backups_dir / filename).resolve()
        if candidate.parent != self.settings.backups_dir.resolve() or not candidate.is_file():
            return None
        return candidate

    async def send_disconnect_alert(self, reason: str) -> dict[str, Any]:
        """在协议端掉线或心跳超时时通过飞书 Webhook / SMTP 邮件发送备用告警。"""
        now_mono = time.monotonic()
        if self._last_alert_monotonic and (now_mono - self._last_alert_monotonic) < self._alert_cooldown_sec:
            return {"sent": False, "reason": "cooldown_active"}

        channels_sent: list[str] = []
        errors: list[str] = []
        webhook_url = self.settings.alert_feishu_webhook_url.strip()
        if webhook_url:
            try:
                proxy = self.settings.http_proxy.strip() or None
                async with httpx.AsyncClient(timeout=10.0, proxy=proxy) as client:
                    resp = await client.post(
                        webhook_url,
                        json={
                            "msg_type": "text",
                            "content": {
                                "text": f"[大肥鱼掉线告警] {reason} ({_now_cst().strftime('%Y-%m-%d %H:%M:%S')})"
                            },
                        },
                    )
                    resp.raise_for_status()
                channels_sent.append("feishu_webhook")
            except (httpx.HTTPError, ValueError) as exc:
                errors.append(f"feishu_webhook: {exc}")

        if self.settings.alert_smtp_host.strip() and self.settings.alert_to_email.strip():
            try:
                await asyncio.to_thread(self._send_smtp_email_sync, reason)
                channels_sent.append("smtp")
            except (smtplib.SMTPException, OSError) as exc:
                errors.append(f"smtp: {exc}")

        if channels_sent:
            self._last_alert_monotonic = now_mono
        return {"sent": bool(channels_sent), "channels": channels_sent, "errors": errors}

    def _send_smtp_email_sync(self, reason: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = "[大肥鱼] QQ协议掉线备用告警"
        msg["From"] = self.settings.alert_smtp_user or "dafeiyu@localhost"
        msg["To"] = self.settings.alert_to_email
        msg.set_content(
            f"大肥鱼智能体监测到 QQ OneBot 协议端连接中断或心跳超时：\n{reason}\n"
            f"告警时间（UTC+8）：{_now_cst().strftime('%Y-%m-%d %H:%M:%S')}"
        )
        with smtplib.SMTP(self.settings.alert_smtp_host, timeout=10) as server:
            if self.settings.alert_smtp_user and self.settings.alert_smtp_password:
                server.starttls()
                server.login(self.settings.alert_smtp_user, self.settings.alert_smtp_password)
            server.send_message(msg)

    def compute_pending_brief_stats(self) -> dict[str, int]:
        """0-Token 纯本地统计待审消息、未解析附件与待处理记忆提案数。"""
        with self.core_db.session() as session:
            unprocessed_msgs = int(
                session.execute(
                    text(
                        "SELECT COUNT(*) FROM raw_messages "
                        "WHERE status = 'UNPROCESSED' AND is_system_command = 0 AND is_local_noise = 0"
                    )
                ).scalar_one()
            )
            unparsed_atts = int(
                session.execute(
                    text(
                        "SELECT COUNT(*) FROM raw_attachments "
                        "WHERE parse_status = 'UNPARSED' AND download_status != 'SKIPPED_TOO_LARGE'"
                    )
                ).scalar_one()
            )
            pending_props = int(
                session.execute(
                    text("SELECT COUNT(*) FROM memory_proposals WHERE status = 'PENDING'")
                ).scalar_one()
            )
        return {
            "unprocessed_messages": unprocessed_msgs,
            "unparsed_attachments": unparsed_atts,
            "pending_memory_proposals": pending_props,
        }

    async def send_pending_brief_if_due(self) -> dict[str, Any]:
        """0-Token 定时向主人私聊发送极简待审简报（无待办时不打扰）。"""
        stats = self.compute_pending_brief_stats()
        total = sum(stats.values())
        if total == 0:
            return {"sent": False, "reason": "nothing_pending", "stats": stats}

        master_qq = self.settings.master_qq_id.strip()
        if not self.onebot or not self.onebot.connected or not master_qq:
            return {"sent": False, "reason": "onebot_offline_or_no_master", "stats": stats}

        text_msg = (
            f"【大肥鱼 0-Token 待审简报】当前孵化群有 {stats['unprocessed_messages']} 条待审消息、"
            f"{stats['unparsed_attachments']} 份待审附件、{stats['pending_memory_proposals']} 条记忆提案待处理。"
        )
        await self.onebot.send_private_msg(master_qq, text_msg)
        return {"sent": True, "stats": stats, "message": text_msg}
