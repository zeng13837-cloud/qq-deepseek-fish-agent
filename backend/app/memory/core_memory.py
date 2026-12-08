"""0-Token 核心记忆与 SOP（L0 <= 800 Tokens 硬红线 + 版本快照与一键回滚）服务。"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Literal

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.db.vectors import VisibilityScope
from app.pipeline.text_utils import TokenEstimator, now_cst_iso

L0_TOKEN_HARD_LIMIT = 800

MemoryLayer = Literal["L0_CORE", "L1_PROFILE", "L1_SOP"]
MemoryCategory = Literal["PERSONA", "PRIVACY_RULE", "OWNER_PREF", "MEMBER_PORTRAIT", "SOP_RULE"]


class MemoryBudgetExceededError(ValueError):
    """启用中的 L0 核心记忆累计超出 800 Tokens 硬上限时抛出。"""

    def __init__(
        self,
        *,
        current_l0_tokens: int,
        projected_l0_tokens: int,
        item_tokens: int,
        limit: int = L0_TOKEN_HARD_LIMIT,
    ) -> None:
        super().__init__(
            f"L0 常驻核心记忆启用总量将达到 {projected_l0_tokens} Tokens，超出硬限 {limit} Tokens"
        )
        self.current_l0_tokens = current_l0_tokens
        self.projected_l0_tokens = projected_l0_tokens
        self.item_tokens = item_tokens
        self.limit = limit

    def to_detail(self) -> dict[str, Any]:
        return {
            "code": "L0_TOKEN_LIMIT_EXCEEDED",
            "message": str(self),
            "current_l0_tokens": self.current_l0_tokens,
            "projected_l0_tokens": self.projected_l0_tokens,
            "item_tokens": self.item_tokens,
            "limit": self.limit,
        }


class CoreMemoryService:
    """严格 0-Token 的 L0/L1 核心记忆管理、Token 红线守卫与历史回滚服务。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        estimator: TokenEstimator | None = None,
    ) -> None:
        self.core_db = core_db
        self.estimator = estimator or TokenEstimator()
        self._write_lock = threading.RLock()

    def count_memory_tokens(self, title: str, content: str) -> int:
        combined = f"{title.strip()}\n{content.strip()}".strip()
        return self.estimator.count_text(combined) if combined else 0

    def get_l0_budget_summary(self, agent_id: str = DEFAULT_AGENT_ID) -> dict[str, Any]:
        with self.core_db.session() as session:
            used = self._query_enabled_l0_tokens(session, agent_id=agent_id, exclude_id=None)
        return {
            "used_tokens": used,
            "limit_tokens": L0_TOKEN_HARD_LIMIT,
            "remaining_tokens": max(0, L0_TOKEN_HARD_LIMIT - used),
            "is_warning": used >= int(L0_TOKEN_HARD_LIMIT * 0.8),
            "is_over_limit": used > L0_TOKEN_HARD_LIMIT,
        }

    @staticmethod
    def _query_enabled_l0_tokens(
        session: Any, *, agent_id: str, exclude_id: str | None
    ) -> int:
        if exclude_id:
            val = session.execute(
                text(
                    "SELECT COALESCE(SUM(token_count), 0) FROM core_memories "
                    "WHERE agent_id = :aid AND memory_layer = 'L0_CORE' "
                    "AND is_enabled = 1 AND id != :eid"
                ),
                {"aid": agent_id, "eid": exclude_id},
            ).scalar_one()
        else:
            val = session.execute(
                text(
                    "SELECT COALESCE(SUM(token_count), 0) FROM core_memories "
                    "WHERE agent_id = :aid AND memory_layer = 'L0_CORE' AND is_enabled = 1"
                ),
                {"aid": agent_id},
            ).scalar_one()
        return int(val or 0)

    def _assert_l0_budget(
        self,
        session: Any,
        *,
        agent_id: str,
        memory_layer: str,
        is_enabled: bool,
        item_tokens: int,
        exclude_id: str | None,
    ) -> None:
        if memory_layer != "L0_CORE" or not is_enabled:
            return
        others_used = self._query_enabled_l0_tokens(
            session, agent_id=agent_id, exclude_id=exclude_id
        )
        projected = others_used + item_tokens
        if projected > L0_TOKEN_HARD_LIMIT:
            raise MemoryBudgetExceededError(
                current_l0_tokens=others_used,
                projected_l0_tokens=projected,
                item_tokens=item_tokens,
            )

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["is_enabled"] = bool(item["is_enabled"])
        item["token_count"] = int(item["token_count"])
        item["priority"] = int(item["priority"])
        item["current_version"] = int(item["current_version"])
        return item

    def list_memories(
        self,
        *,
        memory_layer: str | None = None,
        category: str | None = None,
        visibility_scope: str | None = None,
        is_enabled: bool | None = None,
        agent_id: str = DEFAULT_AGENT_ID,
    ) -> dict[str, Any]:
        conditions = ["agent_id = :aid"]
        params: dict[str, Any] = {"aid": agent_id}
        if memory_layer:
            conditions.append("memory_layer = :layer")
            params["layer"] = memory_layer
        if category:
            conditions.append("category = :cat")
            params["cat"] = category
        if visibility_scope:
            conditions.append("visibility_scope = :scope")
            params["scope"] = visibility_scope
        if is_enabled is not None:
            conditions.append("is_enabled = :en")
            params["en"] = 1 if is_enabled else 0

        where_sql = " AND ".join(conditions)
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"SELECT * FROM core_memories WHERE {where_sql} "
                    "ORDER BY memory_layer ASC, priority ASC, updated_at DESC"
                ),
                params,
            ).mappings().all()
            used = self._query_enabled_l0_tokens(session, agent_id=agent_id, exclude_id=None)

        items = [self._row_to_dict(r) for r in rows]
        return {
            "items": items,
            "count": len(items),
            "l0_budget": {
                "used_tokens": used,
                "limit_tokens": L0_TOKEN_HARD_LIMIT,
                "remaining_tokens": max(0, L0_TOKEN_HARD_LIMIT - used),
                "is_warning": used >= int(L0_TOKEN_HARD_LIMIT * 0.8),
                "is_over_limit": used > L0_TOKEN_HARD_LIMIT,
            },
        }

    def get_memory(self, memory_id: str) -> dict[str, Any] | None:
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM core_memories WHERE id = :id"),
                {"id": memory_id},
            ).mappings().first()
        return self._row_to_dict(row) if row else None

    def create_memory(
        self,
        *,
        title: str,
        content: str,
        memory_layer: MemoryLayer,
        category: MemoryCategory,
        visibility_scope: VisibilityScope = "PRIVATE_OWNER",
        priority: int = 100,
        is_enabled: bool = True,
        source_ref: str = "web_admin",
        change_reason: str = "初始创建",
        agent_id: str = DEFAULT_AGENT_ID,
        profile_id: str | None = DEFAULT_PROFILE_ID,
    ) -> dict[str, Any]:
        cleaned_title = title.strip()
        cleaned_content = content.strip()
        if not cleaned_title or not cleaned_content:
            raise ValueError("记忆标题与正文不能为空")

        with self._write_lock, self.core_db.session() as session:
            return self.create_memory_in_session(
                session,
                title=cleaned_title,
                content=cleaned_content,
                memory_layer=memory_layer,
                category=category,
                visibility_scope=visibility_scope,
                priority=priority,
                is_enabled=is_enabled,
                source_ref=source_ref,
                change_reason=change_reason,
                agent_id=agent_id,
                profile_id=profile_id,
            )

    def create_memory_in_session(
        self,
        session: Any,
        *,
        title: str,
        content: str,
        memory_layer: MemoryLayer,
        category: MemoryCategory,
        visibility_scope: VisibilityScope = "PRIVATE_OWNER",
        priority: int = 100,
        is_enabled: bool = True,
        source_ref: str = "web_admin",
        change_reason: str = "初始创建",
        agent_id: str = DEFAULT_AGENT_ID,
        profile_id: str | None = DEFAULT_PROFILE_ID,
    ) -> dict[str, Any]:
        """在外部传入事务中原子创建核心记忆并落盘首版快照（受写锁与 L0 800T 约束保护）。"""
        cleaned_title = title.strip()
        cleaned_content = content.strip()
        if not cleaned_title or not cleaned_content:
            raise ValueError("记忆标题与正文不能为空")

        tokens = self.count_memory_tokens(cleaned_title, cleaned_content)
        mem_id = f"mem_{uuid.uuid4().hex[:14]}"
        ver_id = f"memv_{uuid.uuid4().hex[:14]}"
        now_iso = now_cst_iso()

        prof = session.execute(
            text("SELECT agent_id, qq_group_id, active_phase FROM group_profiles WHERE id = :pid"),
            {"pid": profile_id or DEFAULT_PROFILE_ID},
        ).mappings().first()
        resolved_aid = str(prof["agent_id"]) if prof else agent_id
        group_id = str(prof["qq_group_id"] or "") if prof else ""
        phase = str(prof["active_phase"] or "INCUBATION") if prof else "INCUBATION"

        self._assert_l0_budget(
            session,
            agent_id=resolved_aid,
            memory_layer=memory_layer,
            is_enabled=is_enabled,
            item_tokens=tokens,
            exclude_id=None,
        )

        session.execute(
            text(
                """
                INSERT INTO core_memories (
                    id, agent_id, profile_id, group_id, project_id, phase,
                    visibility_scope, memory_layer, category, title, content,
                    token_count, priority, is_enabled, source_ref, current_version,
                    created_at, updated_at
                ) VALUES (
                    :id, :aid, :pid, :gid, 'proj_default', :phase,
                    :scope, :layer, :cat, :title, :content,
                    :tokens, :prio, :en, :sref, 1,
                    :now_iso, :now_iso
                )
                """
            ),
            {
                "id": mem_id,
                "aid": resolved_aid,
                "pid": profile_id,
                "gid": group_id,
                "phase": phase,
                "scope": visibility_scope,
                "layer": memory_layer,
                "cat": category,
                "title": cleaned_title,
                "content": cleaned_content,
                "tokens": tokens,
                "prio": int(priority),
                "en": 1 if is_enabled else 0,
                "sref": source_ref.strip() or "web_admin",
                "now_iso": now_iso,
            },
        )
        session.execute(
            text(
                """
                INSERT INTO core_memory_versions (
                    id, memory_id, version_no, content, priority, is_enabled,
                    change_reason, snapshot_at
                ) VALUES (
                    :vid, :mid, 1, :content, :prio, :en, :reason, :now_iso
                )
                """
            ),
            {
                "vid": ver_id,
                "mid": mem_id,
                "content": cleaned_content,
                "prio": int(priority),
                "en": 1 if is_enabled else 0,
                "reason": change_reason.strip() or "初始创建",
                "now_iso": now_iso,
            },
        )
        row = session.execute(
            text("SELECT * FROM core_memories WHERE id = :id"), {"id": mem_id}
        ).mappings().one()
        return self._row_to_dict(row)

    def update_memory(
        self,
        memory_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        memory_layer: MemoryLayer | None = None,
        category: MemoryCategory | None = None,
        visibility_scope: VisibilityScope | None = None,
        priority: int | None = None,
        is_enabled: bool | None = None,
        change_reason: str = "后台编辑更新",
    ) -> dict[str, Any]:
        with self._write_lock, self.core_db.session() as session:
            return self.update_memory_in_session(
                session,
                memory_id,
                title=title,
                content=content,
                memory_layer=memory_layer,
                category=category,
                visibility_scope=visibility_scope,
                priority=priority,
                is_enabled=is_enabled,
                change_reason=change_reason,
            )

    def update_memory_in_session(
        self,
        session: Any,
        memory_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        memory_layer: MemoryLayer | None = None,
        category: MemoryCategory | None = None,
        visibility_scope: VisibilityScope | None = None,
        priority: int | None = None,
        is_enabled: bool | None = None,
        change_reason: str = "后台编辑更新",
    ) -> dict[str, Any]:
        """在外部传入事务中原子更新核心记忆并写入增量版本快照。"""
        existing = session.execute(
            text("SELECT * FROM core_memories WHERE id = :id"), {"id": memory_id}
        ).mappings().first()
        if existing is None:
            raise ValueError(f"未找到核心记忆: {memory_id}")

        new_title = title.strip() if title is not None else str(existing["title"])
        new_content = content.strip() if content is not None else str(existing["content"])
        if not new_title or not new_content:
            raise ValueError("记忆标题与正文不能为空")

        new_layer = memory_layer or str(existing["memory_layer"])
        new_cat = category or str(existing["category"])
        new_scope = visibility_scope or str(existing["visibility_scope"])
        new_prio = int(priority) if priority is not None else int(existing["priority"])
        new_enabled = bool(existing["is_enabled"]) if is_enabled is None else bool(is_enabled)
        new_tokens = self.count_memory_tokens(new_title, new_content)

        self._assert_l0_budget(
            session,
            agent_id=str(existing["agent_id"]),
            memory_layer=new_layer,
            is_enabled=new_enabled,
            item_tokens=new_tokens,
            exclude_id=memory_id,
        )

        max_ver = session.execute(
            text(
                "SELECT COALESCE(MAX(version_no), 0) FROM core_memory_versions "
                "WHERE memory_id = :mid"
            ),
            {"mid": memory_id},
        ).scalar_one()
        next_ver = max(int(existing["current_version"]) + 1, int(max_ver) + 1)
        now_iso = now_cst_iso()

        session.execute(
            text(
                """
                UPDATE core_memories
                SET title = :title,
                    content = :content,
                    memory_layer = :layer,
                    category = :cat,
                    visibility_scope = :scope,
                    token_count = :tokens,
                    priority = :prio,
                    is_enabled = :en,
                    current_version = :ver,
                    updated_at = :now_iso
                WHERE id = :id
                """
            ),
            {
                "id": memory_id,
                "title": new_title,
                "content": new_content,
                "layer": new_layer,
                "cat": new_cat,
                "scope": new_scope,
                "tokens": new_tokens,
                "prio": new_prio,
                "en": 1 if new_enabled else 0,
                "ver": next_ver,
                "now_iso": now_iso,
            },
        )
        session.execute(
            text(
                """
                INSERT INTO core_memory_versions (
                    id, memory_id, version_no, content, priority, is_enabled,
                    change_reason, snapshot_at
                ) VALUES (
                    :vid, :mid, :ver, :content, :prio, :en, :reason, :now_iso
                )
                """
            ),
            {
                "vid": f"memv_{uuid.uuid4().hex[:14]}",
                "mid": memory_id,
                "ver": next_ver,
                "content": new_content,
                "prio": new_prio,
                "en": 1 if new_enabled else 0,
                "reason": change_reason.strip() or "后台编辑更新",
                "now_iso": now_iso,
            },
        )
        row = session.execute(
            text("SELECT * FROM core_memories WHERE id = :id"), {"id": memory_id}
        ).mappings().one()
        return self._row_to_dict(row)

    def delete_memory(self, memory_id: str) -> dict[str, Any]:
        with self._write_lock, self.core_db.session() as session:
            res = session.execute(
                text("DELETE FROM core_memories WHERE id = :id"), {"id": memory_id}
            )
            if not res.rowcount:
                raise ValueError(f"未找到核心记忆: {memory_id}")
        return {"deleted": True, "memory_id": memory_id}

    def list_versions(self, memory_id: str) -> list[dict[str, Any]]:
        with self.core_db.session() as session:
            exists = session.execute(
                text("SELECT 1 FROM core_memories WHERE id = :id"), {"id": memory_id}
            ).first()
            if exists is None:
                raise ValueError(f"未找到核心记忆: {memory_id}")
            rows = session.execute(
                text(
                    "SELECT * FROM core_memory_versions WHERE memory_id = :mid "
                    "ORDER BY version_no DESC"
                ),
                {"mid": memory_id},
            ).mappings().all()
        items = []
        for r in rows:
            d = dict(r)
            d["version_no"] = int(d["version_no"])
            d["priority"] = int(d["priority"])
            d["is_enabled"] = bool(d["is_enabled"])
            items.append(d)
        return items

    def rollback_memory(
        self, memory_id: str, *, version_no: int, change_reason: str = ""
    ) -> dict[str, Any]:
        """回滚至指定历史版本（同时受 L0 800 Token 红线约束，并保留新快照链）。"""
        with self._write_lock, self.core_db.session() as session:
            existing = session.execute(
                text("SELECT * FROM core_memories WHERE id = :id"), {"id": memory_id}
            ).mappings().first()
            if existing is None:
                raise ValueError(f"未找到核心记忆: {memory_id}")
            target_ver = session.execute(
                text(
                    "SELECT * FROM core_memory_versions "
                    "WHERE memory_id = :mid AND version_no = :vno"
                ),
                {"mid": memory_id, "vno": int(version_no)},
            ).mappings().first()
            if target_ver is None:
                raise ValueError(f"未找到版本快照 v{version_no}")

            restored_content = str(target_ver["content"])
            restored_prio = int(target_ver["priority"])
            restored_enabled = bool(target_ver["is_enabled"])
            restored_tokens = self.count_memory_tokens(str(existing["title"]), restored_content)

            self._assert_l0_budget(
                session,
                agent_id=str(existing["agent_id"]),
                memory_layer=str(existing["memory_layer"]),
                is_enabled=restored_enabled,
                item_tokens=restored_tokens,
                exclude_id=memory_id,
            )

            max_ver = session.execute(
                text(
                    "SELECT COALESCE(MAX(version_no), 0) FROM core_memory_versions "
                    "WHERE memory_id = :mid"
                ),
                {"mid": memory_id},
            ).scalar_one()
            next_ver = max(int(existing["current_version"]) + 1, int(max_ver) + 1)
            now_iso = now_cst_iso()
            reason = change_reason.strip() or f"回滚至 v{int(version_no)}"

            session.execute(
                text(
                    """
                    UPDATE core_memories
                    SET content = :content,
                        token_count = :tokens,
                        priority = :prio,
                        is_enabled = :en,
                        current_version = :ver,
                        updated_at = :now_iso
                    WHERE id = :id
                    """
                ),
                {
                    "id": memory_id,
                    "content": restored_content,
                    "tokens": restored_tokens,
                    "prio": restored_prio,
                    "en": 1 if restored_enabled else 0,
                    "ver": next_ver,
                    "now_iso": now_iso,
                },
            )
            session.execute(
                text(
                    """
                    INSERT INTO core_memory_versions (
                        id, memory_id, version_no, content, priority, is_enabled,
                        change_reason, snapshot_at
                    ) VALUES (
                        :vid, :mid, :ver, :content, :prio, :en, :reason, :now_iso
                    )
                    """
                ),
                {
                    "vid": f"memv_{uuid.uuid4().hex[:14]}",
                    "mid": memory_id,
                    "ver": next_ver,
                    "content": restored_content,
                    "prio": restored_prio,
                    "en": 1 if restored_enabled else 0,
                    "reason": reason,
                    "now_iso": now_iso,
                },
            )
            row = session.execute(
                text("SELECT * FROM core_memories WHERE id = :id"), {"id": memory_id}
            ).mappings().one()
        return self._row_to_dict(row)
