"""Phase 6 防重定时流水线服务：0-Token 空跑探测初筛、定时群务 DRAFT 提案与重启防重水位线。"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.gateway.finops_breaker import FinOpsGateway
from app.gateway.sanitizer import sanitize_group_response
from app.pipeline.contracts import CleanerProtocol
from app.pipeline.text_utils import now_cst, now_cst_iso
from app.services.group_manager import GroupManagerService

logger = logging.getLogger(__name__)

MAX_SCHEDULED_SCREEN_BATCH = 45
_DEFAULT_SCHEDULER_PREFS: dict[str, Any] = {
    "group_proposal_enabled": False,
    "group_proposal_cron": "0 20 * * 0",
    "screen_batch_limit": 30,
}


class SchedulerJobsService:
    """管理定时纯文字防重初筛、周期群务 DRAFT 提案与 APScheduler 动态调度。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        cleaner: CleanerProtocol,
        group_manager: GroupManagerService,
        finops_gateway: FinOpsGateway,
        onebot_adapter: OneBotV11Adapter | None = None,
        backup_alert: Any | None = None,
        weekly_insight: Any | None = None,
        owner_scheduler: Any | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.cleaner = cleaner
        self.group_manager = group_manager
        self.finops = finops_gateway
        self.onebot = onebot_adapter
        self.backup_alert = backup_alert
        self.weekly_insight = weekly_insight
        self.owner_scheduler = owner_scheduler
        self._job_locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, key: str) -> asyncio.Lock:
        lock = self._job_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._job_locks[key] = lock
        return lock

    def recover_stale_jobs(self, stale_minutes: int = 0) -> int:
        """进程启动时回收上次意外中断遗留的异步任务；EXPORT_SYNC 保留队列并在崩溃中断后回拨 QUEUED 续跑。"""
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            if stale_minutes <= 0:
                res_other = session.execute(
                    text(
                        """
                        UPDATE async_jobs
                        SET status = 'FAILED',
                            error_message = COALESCE(NULLIF(error_message, ''), '进程重启恢复清理未完成任务'),
                            updated_at = :now_iso
                        WHERE status IN ('RUNNING', 'QUEUED') AND job_type != 'EXPORT_SYNC'
                        """
                    ),
                    {"now_iso": now_iso},
                )
                res_sync = session.execute(
                    text(
                        """
                        UPDATE async_jobs
                        SET status = 'QUEUED',
                            updated_at = :now_iso
                        WHERE status = 'RUNNING' AND job_type = 'EXPORT_SYNC'
                        """
                    ),
                    {"now_iso": now_iso},
                )
                return int(res_other.rowcount or 0) + int(res_sync.rowcount or 0)

            cutoff = (now_cst() - timedelta(minutes=stale_minutes)).isoformat(
                timespec="milliseconds"
            )
            res_other = session.execute(
                text(
                    """
                    UPDATE async_jobs
                    SET status = 'FAILED',
                        error_message = COALESCE(NULLIF(error_message, ''), '进程重启恢复清理未完成任务'),
                        updated_at = :now_iso
                    WHERE status IN ('RUNNING', 'QUEUED')
                      AND job_type != 'EXPORT_SYNC'
                      AND updated_at < :cutoff
                    """
                ),
                {"now_iso": now_iso, "cutoff": cutoff},
            )
            res_sync = session.execute(
                text(
                    """
                    UPDATE async_jobs
                    SET status = 'QUEUED',
                        updated_at = :now_iso
                    WHERE status = 'RUNNING'
                      AND job_type = 'EXPORT_SYNC'
                      AND updated_at < :cutoff
                    """
                ),
                {"now_iso": now_iso, "cutoff": cutoff},
            )
            return int(res_other.rowcount or 0) + int(res_sync.rowcount or 0)

    def get_scheduler_config(self, profile_id: str = DEFAULT_PROFILE_ID) -> dict[str, Any]:
        """读取定时初筛、定时群务提案与待审简报配置，及最近运行/跳过状态。"""
        with self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT id, qq_group_id, auto_screen_enabled, auto_screen_cron, "
                    "digest_brief_enabled, digest_brief_cron, dynamic_schema_json "
                    "FROM group_profiles WHERE id = :pid"
                ),
                {"pid": profile_id},
            ).mappings().first()
            last_screen = session.execute(
                text(
                    "SELECT id, status, payload_json, error_message, updated_at "
                    "FROM async_jobs WHERE job_type = 'INITIAL_SCREEN' "
                    "ORDER BY created_at DESC LIMIT 1"
                )
            ).mappings().first()
            last_prop = session.execute(
                text(
                    "SELECT id, status, payload_json, error_message, updated_at "
                    "FROM async_jobs WHERE job_type = 'GROUP_PROPOSAL_GEN' "
                    "ORDER BY created_at DESC LIMIT 1"
                )
            ).mappings().first()

        schema_dict: dict[str, Any] = {}
        if prof and prof["dynamic_schema_json"]:
            try:
                schema_dict = json.loads(str(prof["dynamic_schema_json"]))
            except ValueError:
                schema_dict = {}
        prefs = {
            **_DEFAULT_SCHEDULER_PREFS,
            **(schema_dict.get("_scheduler_prefs") or {}),
        }

        def _parse_job(row: Any) -> dict[str, Any] | None:
            if row is None:
                return None
            out = dict(row)
            try:
                out["payload"] = json.loads(out.pop("payload_json") or "{}")
            except ValueError:
                out["payload"] = {}
            return out

        return {
            "profile_id": profile_id,
            "auto_screen_enabled": bool(prof["auto_screen_enabled"]) if prof else False,
            "auto_screen_cron": str(prof["auto_screen_cron"]) if prof else "0 22 * * *",
            "screen_batch_limit": min(
                MAX_SCHEDULED_SCREEN_BATCH, max(1, int(prefs.get("screen_batch_limit") or 30))
            ),
            "group_proposal_enabled": bool(prefs.get("group_proposal_enabled", False)),
            "group_proposal_cron": str(prefs.get("group_proposal_cron") or "0 20 * * 0"),
            "digest_brief_enabled": bool(prof["digest_brief_enabled"]) if prof else True,
            "digest_brief_cron": str(prof["digest_brief_cron"]) if prof else "0 21 * * *",
            "last_screen_job": _parse_job(last_screen),
            "last_proposal_job": _parse_job(last_prop),
        }

    def update_scheduler_config(
        self,
        *,
        profile_id: str = DEFAULT_PROFILE_ID,
        auto_screen_enabled: bool | None = None,
        auto_screen_cron: str | None = None,
        screen_batch_limit: int | None = None,
        group_proposal_enabled: bool | None = None,
        group_proposal_cron: str | None = None,
        digest_brief_enabled: bool | None = None,
        digest_brief_cron: str | None = None,
    ) -> dict[str, Any]:
        """更新定时流水线配置（保持 _scheduler_prefs 在 dynamic_schema_json 中不丢失）。"""
        from apscheduler.triggers.cron import CronTrigger

        for cron_val in (auto_screen_cron, group_proposal_cron, digest_brief_cron):
            if cron_val is not None:
                CronTrigger.from_crontab(cron_val.strip())

        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT auto_screen_enabled, auto_screen_cron, "
                    "digest_brief_enabled, digest_brief_cron, dynamic_schema_json "
                    "FROM group_profiles WHERE id = :pid"
                ),
                {"pid": profile_id},
            ).mappings().first()
            if prof is None:
                raise LookupError(f"未找到群配置 {profile_id}")

            try:
                schema_dict = json.loads(str(prof["dynamic_schema_json"] or "{}"))
            except ValueError:
                schema_dict = {}
            prefs = {
                **_DEFAULT_SCHEDULER_PREFS,
                **(schema_dict.get("_scheduler_prefs") or {}),
            }
            if group_proposal_enabled is not None:
                prefs["group_proposal_enabled"] = bool(group_proposal_enabled)
            if group_proposal_cron is not None:
                prefs["group_proposal_cron"] = group_proposal_cron.strip()
            if screen_batch_limit is not None:
                prefs["screen_batch_limit"] = min(
                    MAX_SCHEDULED_SCREEN_BATCH, max(1, int(screen_batch_limit))
                )
            schema_dict["_scheduler_prefs"] = prefs

            next_auto_scr = (
                int(auto_screen_enabled)
                if auto_screen_enabled is not None
                else int(prof["auto_screen_enabled"])
            )
            next_scr_cron = (
                auto_screen_cron.strip()
                if auto_screen_cron is not None
                else str(prof["auto_screen_cron"])
            )
            next_brief_en = (
                int(digest_brief_enabled)
                if digest_brief_enabled is not None
                else int(prof["digest_brief_enabled"])
            )
            next_brief_cron = (
                digest_brief_cron.strip()
                if digest_brief_cron is not None
                else str(prof["digest_brief_cron"])
            )

            session.execute(
                text(
                    """
                    UPDATE group_profiles
                    SET auto_screen_enabled = :ase,
                        auto_screen_cron = :ascron,
                        digest_brief_enabled = :dbe,
                        digest_brief_cron = :dbcron,
                        dynamic_schema_json = :dyn,
                        updated_at = :now_iso
                    WHERE id = :pid
                    """
                ),
                {
                    "ase": next_auto_scr,
                    "ascron": next_scr_cron,
                    "dbe": next_brief_en,
                    "dbcron": next_brief_cron,
                    "dyn": json.dumps(schema_dict, ensure_ascii=False),
                    "now_iso": now_iso,
                    "pid": profile_id,
                },
            )
        return self.get_scheduler_config(profile_id=profile_id)

    def sync_apscheduler_jobs(self, scheduler: Any) -> None:
        """将数据库中的 Phase 6 开关与 Cron 表达式同步到 APScheduler 实例。"""
        if scheduler is None:
            return
        from apscheduler.triggers.cron import CronTrigger

        cfg = self.get_scheduler_config()
        tz = self.settings.tz

        if cfg["auto_screen_enabled"]:
            scheduler.add_job(
                self.run_initial_screen_job,
                CronTrigger.from_crontab(cfg["auto_screen_cron"], timezone=tz),
                id="phase6_initial_screen",
                replace_existing=True,
            )
        elif scheduler.get_job("phase6_initial_screen") is not None:
            scheduler.remove_job("phase6_initial_screen")

        if cfg["group_proposal_enabled"]:
            scheduler.add_job(
                self.run_group_proposal_job,
                CronTrigger.from_crontab(cfg["group_proposal_cron"], timezone=tz),
                id="phase6_group_proposal_gen",
                replace_existing=True,
            )
        elif scheduler.get_job("phase6_group_proposal_gen") is not None:
            scheduler.remove_job("phase6_group_proposal_gen")

        if self.backup_alert is not None:
            if cfg["digest_brief_enabled"]:
                scheduler.add_job(
                    self.backup_alert.send_pending_brief_if_due,
                    CronTrigger.from_crontab(cfg["digest_brief_cron"], timezone=tz),
                    id="daily_pending_brief",
                    replace_existing=True,
                )
            elif scheduler.get_job("daily_pending_brief") is not None:
                scheduler.remove_job("daily_pending_brief")

        if self.weekly_insight is not None:
            w_cfg = self.weekly_insight.get_settings()
            if w_cfg.get("enabled"):
                scheduler.add_job(
                    self.run_weekly_insight_job,
                    CronTrigger.from_crontab(str(w_cfg.get("cron") or "30 20 * * 0"), timezone=tz),
                    id="phase15_weekly_insight",
                    replace_existing=True,
                )
            elif scheduler.get_job("phase15_weekly_insight") is not None:
                scheduler.remove_job("phase15_weekly_insight")

        if self.owner_scheduler is not None:
            scheduler.add_job(
                self.owner_scheduler.evaluate_due_schedules,
                "interval",
                seconds=60,
                id="phase16_owner_schedules",
                replace_existing=True,
            )

    def list_async_jobs(
        self,
        *,
        job_type: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        conditions: list[str] = ["1 = 1"]
        params: dict[str, Any] = {"lim": limit, "off": offset}
        if job_type:
            conditions.append("job_type = :jt")
            params["jt"] = job_type
        where_sql = " AND ".join(conditions)
        with self.core_db.session() as session:
            total = int(
                session.execute(
                    text(f"SELECT COUNT(*) FROM async_jobs WHERE {where_sql}"), params
                ).scalar_one()
                or 0
            )
            rows = session.execute(
                text(
                    f"SELECT * FROM async_jobs WHERE {where_sql} "
                    "ORDER BY created_at DESC LIMIT :lim OFFSET :off"
                ),
                params,
            ).mappings().all()
        items: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            try:
                item["payload"] = json.loads(item.pop("payload_json") or "{}")
            except ValueError:
                item["payload"] = {}
            items.append(item)
        return {"items": items, "total": total}

    def _has_idempotent_success(self, job_type: str, idempotency_key: str) -> bool:
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    """
                    SELECT id FROM async_jobs
                    WHERE job_type = :jt
                      AND status = 'SUCCEEDED'
                      AND json_extract(payload_json, '$.idempotency_key') = :ikey
                    LIMIT 1
                    """
                ),
                {"jt": job_type, "ikey": idempotency_key},
            ).first()
        return row is not None

    def _insert_job(self, job_type: str, status: str, payload: dict[str, Any], error: str | None = None) -> str:
        jid = f"job_{uuid.uuid4().hex[:14]}"
        now_iso = now_cst_iso()
        pct = 100 if status == "SUCCEEDED" else 0
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO async_jobs (
                        id, job_type, payload_json, status, progress_pct,
                        attempts, max_attempts, error_message, created_at, updated_at
                    ) VALUES (
                        :id, :jt, :payload, :st, :pct,
                        1, 1, :err, :now_iso, :now_iso
                    )
                    """
                ),
                {
                    "id": jid,
                    "jt": job_type,
                    "payload": json.dumps(payload, ensure_ascii=False),
                    "st": status,
                    "pct": pct,
                    "err": error,
                    "now_iso": now_iso,
                },
            )
        return jid

    def _finish_job(
        self, job_id: str, *, status: str, payload: dict[str, Any], error: str | None = None
    ) -> None:
        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            session.execute(
                text(
                    """
                    UPDATE async_jobs
                    SET status = :st,
                        progress_pct = :pct,
                        payload_json = :payload,
                        error_message = :err,
                        updated_at = :now_iso
                    WHERE id = :id
                    """
                ),
                {
                    "id": job_id,
                    "st": status,
                    "pct": 100 if status == "SUCCEEDED" else 0,
                    "payload": json.dumps(payload, ensure_ascii=False),
                    "err": error,
                    "now_iso": now_iso,
                },
            )

    async def run_initial_screen_job(
        self,
        *,
        profile_id: str = DEFAULT_PROFILE_ID,
        force: bool = False,
    ) -> dict[str, Any]:
        """纯文字防重定时初筛：严格 0-Token 空跑探测，有新消息时再经 FinOps 批量初筛。"""
        lock = self._lock_for(f"INITIAL_SCREEN:{profile_id}")
        async with lock:
            cfg = self.get_scheduler_config(profile_id=profile_id)
            cst_date = now_cst().strftime("%Y-%m-%d")
            ikey = (
                f"INITIAL_SCREEN:{profile_id}:manual:{uuid.uuid4().hex[:8]}"
                if force
                else f"INITIAL_SCREEN:{profile_id}:{cst_date}"
            )
            if not force and self._has_idempotent_success("INITIAL_SCREEN", ikey):
                return {
                    "skipped": True,
                    "reason": "ALREADY_EXECUTED_TODAY",
                    "processed_count": 0,
                    "idempotency_key": ikey,
                }

            batch_limit = min(MAX_SCHEDULED_SCREEN_BATCH, int(cfg["screen_batch_limit"]))
            # 0-Token 本地探针：仅查 UNPROCESSED 非空、非噪声、非撤回、非系统命令消息
            with self.core_db.session() as session:
                running = session.execute(
                    text(
                        "SELECT id FROM async_jobs "
                        "WHERE job_type = 'INITIAL_SCREEN' AND status = 'RUNNING' LIMIT 1"
                    )
                ).first()
                if running is not None:
                    return {"skipped": True, "reason": "SKIPPED_RUNNING", "processed_count": 0}

                msg_rows = session.execute(
                    text(
                        """
                        SELECT id FROM raw_messages
                        WHERE profile_id = :pid
                          AND status = 'UNPROCESSED'
                          AND is_recalled = 0
                          AND is_system_command = 0
                          AND is_local_noise = 0
                          AND TRIM(plain_text) != ''
                        ORDER BY msg_timestamp ASC
                        LIMIT :lim
                        """
                    ),
                    {"pid": profile_id, "lim": batch_limit},
                ).scalars().all()
            msg_ids = [str(m) for m in msg_rows]

            # 严禁空跑写入预算表或发任何 LLM 请求
            if not msg_ids:
                skip_payload = {
                    "skipped_empty": True,
                    "reason": "NO_VALID_MESSAGES",
                    "processed_count": 0,
                    "tokens": 0,
                }
                jid = self._insert_job("INITIAL_SCREEN", "SUCCEEDED", skip_payload)
                return {
                    "job_id": jid,
                    "skipped": True,
                    "reason": "NO_VALID_MESSAGES",
                    "processed_count": 0,
                }

            job_payload: dict[str, Any] = {
                "idempotency_key": ikey,
                "candidate_count": len(msg_ids),
                "processed_count": 0,
            }
            job_id = self._insert_job("INITIAL_SCREEN", "RUNNING", job_payload)

            try:
                screen_out = await self.cleaner.screen_messages(msg_ids, profile_id=profile_id)
                job_payload["processed_count"] = screen_out.processed_count
                job_payload["skipped"] = screen_out.skipped
                job_payload["reason"] = screen_out.reason
                job_payload["billing"] = screen_out.billing
                if screen_out.skipped or screen_out.processed_count == 0:
                    job_payload.pop("idempotency_key", None)
                self._finish_job(job_id, status="SUCCEEDED", payload=job_payload)
                return {
                    "job_id": job_id,
                    "skipped": screen_out.skipped,
                    "reason": screen_out.reason,
                    "processed_count": screen_out.processed_count,
                    "billing": screen_out.billing,
                }
            except Exception as exc:
                self._finish_job(job_id, status="FAILED", payload=job_payload, error=str(exc))
                raise

    async def run_group_proposal_job(
        self,
        *,
        profile_id: str = DEFAULT_PROFILE_ID,
        force: bool = False,
    ) -> dict[str, Any]:
        """周期定时群务整理提案：只读 v_public_published_docs 生成 DRAFT 草稿，绝不跳过主人确认直发群。"""
        lock = self._lock_for(f"GROUP_PROPOSAL_GEN:{profile_id}")
        async with lock:
            cst_date = now_cst().strftime("%Y-%m-%d")
            ikey = (
                f"GROUP_PROPOSAL_GEN:{profile_id}:manual:{uuid.uuid4().hex[:8]}"
                if force
                else f"GROUP_PROPOSAL_GEN:{profile_id}:{cst_date}"
            )
            if not force and self._has_idempotent_success("GROUP_PROPOSAL_GEN", ikey):
                return {"skipped": True, "reason": "ALREADY_EXECUTED_TODAY"}

            with self.core_db.session() as session:
                prof = session.execute(
                    text("SELECT agent_id, qq_group_id FROM group_profiles WHERE id = :pid"),
                    {"pid": profile_id},
                ).mappings().first()
                agent_id = str(prof["agent_id"]) if prof else DEFAULT_AGENT_ID
                group_id = (
                    str(prof["qq_group_id"] or "") if prof else ""
                ) or str(self.settings.target_group_id or "").strip()

                # 代码铁律 #1：公开群务草案严禁读取 PRIVATE_OWNER 或 PRIVATE_NOTE，只读安全视图并按群过滤
                is_primary_grp = not group_id or profile_id == DEFAULT_PROFILE_ID
                pub_docs = session.execute(
                    text(
                        "SELECT id, title, topic_name, content_md, updated_at "
                        "FROM v_public_published_docs "
                        "WHERE (:is_primary = 1 OR group_id = :gid OR COALESCE(group_id, '') = '') "
                        "ORDER BY updated_at DESC LIMIT 8"
                    ),
                    {"is_primary": 1 if is_primary_grp else 0, "gid": group_id},
                ).mappings().all()
                pub_todos = session.execute(
                    text(
                        "SELECT id, title, status FROM todos "
                        "WHERE visibility_scope = 'PUBLIC_GROUP' "
                        "  AND (:gid = '' OR group_id = :gid) "
                        "  AND status IN ('DRAFT', 'IN_PROGRESS') "
                        "ORDER BY updated_at DESC LIMIT 6"
                    ),
                    {"gid": group_id},
                ).mappings().all()

            if not pub_docs and not pub_todos:
                payload_empty = {"skipped_empty": True, "reason": "NO_PUBLIC_CONTENT"}
                jid = self._insert_job("GROUP_PROPOSAL_GEN", "SUCCEEDED", payload_empty)
                return {"job_id": jid, "skipped": True, "reason": "NO_PUBLIC_CONTENT"}

            if not group_id:
                group_id = "default_group"

            job_payload: dict[str, Any] = {"idempotency_key": ikey, "group_id": group_id}
            job_id = self._insert_job("GROUP_PROPOSAL_GEN", "RUNNING", job_payload)

            try:
                lines = [f"【阶段群务共识与待办简报 · {cst_date}】"]
                if pub_docs:
                    lines.append("近期公开沉淀议题：")
                    for idx, d in enumerate(pub_docs[:5], start=1):
                        lines.append(f"{idx}. 《{d['title']}》[{d['topic_name'] or '公共讨论'}]")
                if pub_todos:
                    lines.append("当前推进中待办：")
                    for td in pub_todos[:5]:
                        lines.append(f"- [{td['status']}] {td['title']}")

                raw_notice = "\n".join(lines)
                sanitized = sanitize_group_response(raw_notice)
                safe_notice = sanitized.safe_text

                prop_id = f"prop_{uuid.uuid4().hex[:16]}"
                now_iso = now_cst_iso()
                payload_obj = {
                    "content": safe_notice,
                    "source_doc_count": len(pub_docs),
                    "source_todo_count": len(pub_todos),
                    "fallback_manual_text": f"请确认或复制以下公告正文至 QQ 群 [{group_id}]：\n\n{safe_notice}",
                }
                with self.core_db.session() as session:
                    session.execute(
                        text(
                            """
                            INSERT INTO group_action_proposals (
                                id, agent_id, profile_id, group_id, action_type, confirm_code,
                                payload_json, trigger_source, status, expires_at, created_at
                            ) VALUES (
                                :id, :aid, :pid, :gid, 'PUBLISH_ANNOUNCEMENT', 'DRAFT',
                                :payload, 'SCHEDULED_P1', 'DRAFT', :now_iso, :now_iso
                            )
                            """
                        ),
                        {
                            "id": prop_id,
                            "aid": agent_id,
                            "pid": profile_id,
                            "gid": group_id,
                            "payload": json.dumps(payload_obj, ensure_ascii=False),
                            "now_iso": now_iso,
                        },
                    )

                job_payload["proposal_id"] = prop_id
                job_payload["proposal_status"] = "DRAFT"
                self._finish_job(job_id, status="SUCCEEDED", payload=job_payload)
                return {
                    "job_id": job_id,
                    "skipped": False,
                    "proposal_id": prop_id,
                    "status": "DRAFT",
                    "group_id": group_id,
                }
            except Exception as exc:
                self._finish_job(job_id, status="FAILED", payload=job_payload, error=str(exc))
                raise

    async def run_weekly_insight_job(self, *, force: bool = False) -> dict[str, Any]:
        """每周三层商情洞察定时调度（复用 SCHEDULED_BRIEF 零 DDL，周内幂等防重）。"""
        if self.weekly_insight is None:
            return {"skipped": True, "reason": "WEEKLY_INSIGHT_NOT_CONFIGURED"}
        lock = self._lock_for("WEEKLY_INSIGHT")
        async with lock:
            iso_cal = now_cst().isocalendar()
            week_key = f"{iso_cal.year}-W{iso_cal.week:02d}"
            ikey = f"WEEKLY_INSIGHT:manual:{uuid.uuid4().hex[:8]}" if force else f"WEEKLY_INSIGHT:{week_key}"
            if not force and self._has_idempotent_success("SCHEDULED_BRIEF", ikey):
                return {"skipped": True, "reason": "ALREADY_EXECUTED_THIS_WEEK"}
            job_payload = {"idempotency_key": ikey, "brief_kind": "WEEKLY_INSIGHT", "week_key": week_key}
            job_id = self._insert_job("SCHEDULED_BRIEF", "RUNNING", job_payload)
            try:
                res = await self.weekly_insight.generate_weekly_report(force=force)
                self._finish_job(
                    job_id,
                    status="SUCCEEDED",
                    payload={**job_payload, "skipped": bool(res.get("skipped")), "doc_id": res.get("doc_id")},
                )
                return {"job_id": job_id, **res}
            except Exception as exc:
                self._finish_job(job_id, status="FAILED", payload=job_payload, error=str(exc))
                raise
