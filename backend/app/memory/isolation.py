"""同源双轨硬拆分、密级升降级迁移、30天回收站、四端级联硬清除与独立拆迁导出引擎。"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.adapters.exporters.base import ExportDocumentPayload, ExportRegistry
from app.adapters.exporters.local_md import render_markdown_document, slugify_title
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.db.vectors import PrivateVectorStore, PublicVectorStore, SqliteVecStore, VisibilityScope
from app.memory.entity_graph import EntityGraphService
from app.pipeline.contracts import (
    ApprovalRequiredError,
    ChunkConfig,
    ChunkerProtocol,
    ConcurrencyConflictError,
    EmbedderProtocol,
    IsolationViolationError,
)
from app.pipeline.embedder import VectorRegistryManager
from app.pipeline.text_utils import cst_plus_days_iso, now_cst_iso

_VALID_DOC_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{3,64}$")


def _make_doc_id(prefix: str = "doc") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _validate_doc_id(doc_id: str) -> str:
    cleaned = doc_id.strip()
    if not _VALID_DOC_ID_RE.match(cleaned):
        raise ValueError(f"非法文档 ID 格式（仅允许字母/数字/_/-，长度 3~64）: {doc_id}")
    return cleaned


def _next_monotonic_cst_iso(previous_iso: str | None = None) -> str:
    """生成严格递增的北京时间 ISO 字符串，避免同毫秒并发写入导致乐观锁时间戳碰撞。"""
    now_iso = now_cst_iso()
    if previous_iso and now_iso <= previous_iso:
        try:
            prev_dt = datetime.fromisoformat(previous_iso)
            return (prev_dt + timedelta(milliseconds=1)).isoformat(timespec="milliseconds")
        except ValueError:
            return now_iso
    return now_iso


class KnowledgeIsolationService:
    """管理知识库真相源的双轨物理隔离、生命周期流转与独立拆迁导出。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        public_vec: PublicVectorStore,
        private_vec: PrivateVectorStore,
        settings: Settings,
        chunker: ChunkerProtocol,
        embedder: EmbedderProtocol,
        export_registry: ExportRegistry,
        registry_manager: VectorRegistryManager | None = None,
        entity_graph: EntityGraphService | None = None,
    ) -> None:
        self.core_db = core_db
        self.public_vec = public_vec
        self.private_vec = private_vec
        self.settings = settings
        self.chunker = chunker
        self.embedder = embedder
        self.export_registry = export_registry
        self.registry_manager = registry_manager or VectorRegistryManager(
            core_db=core_db, public_vec=public_vec, private_vec=private_vec
        )
        self.entity_graph = entity_graph or EntityGraphService(core_db)
        self._publish_locks: dict[str, asyncio.Lock] = {}

    def _store_for(self, scope: VisibilityScope) -> SqliteVecStore:
        return self.public_vec if scope == "PUBLIC_GROUP" else self.private_vec

    def _get_doc_row(self, doc_id: str) -> dict[str, Any] | None:
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM kb_documents WHERE id = :id"),
                {"id": doc_id},
            ).mappings().first()
        return dict(row) if row else None

    def _get_child_private_notes(self, parent_doc_id: str) -> list[dict[str, Any]]:
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    "SELECT * FROM kb_documents "
                    "WHERE parent_doc_id = :pid AND doc_kind = 'PRIVATE_NOTE' "
                    "ORDER BY created_at ASC"
                ),
                {"pid": parent_doc_id},
            ).mappings().all()
        return [dict(r) for r in rows]

    def _resolve_proposer_name(self, proposer_qq_id: str | None) -> str:
        if not proposer_qq_id:
            return "管理员"
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT custom_alias, latest_nickname "
                    "FROM member_identities WHERE qq_user_id = :qq"
                ),
                {"qq": proposer_qq_id},
            ).mappings().first()
        if not row:
            return "群友"
        return str(row["custom_alias"] or row["latest_nickname"] or "群友").strip()

    def save_dual_track(
        self,
        doc_id: str | None = None,
        *,
        title: str,
        public_content_md: str,
        private_note_md: str = "",
        visibility_scope: VisibilityScope = "PUBLIC_GROUP",
        doc_kind: str = "INSIGHT_CARD",
        topic_name: str = "",
        tags: list[str] | None = None,
        maturity_status: str = "EMERGING",
        proposer_qq_id: str | None = None,
        source_raw_msg_ids: list[str] | None = None,
        source_att_ids: list[str] | None = None,
        dynamic_metadata: dict[str, Any] | None = None,
        sync_external_enabled: bool = True,
        chunk_strategy_id: str = "default_paragraph",
        chunk_strategy_version: str = "v1",
        expected_updated_at: str | None = None,
        group_id: str | None = None,
        profile_id: str | None = None,
    ) -> dict[str, Any]:
        """代码铁律 #3：同源双轨硬拆分保存；private_note_md 非空时强制写入独立 PRIVATE_NOTE。"""
        if visibility_scope == "PUBLIC_GROUP" and doc_kind == "PRIVATE_NOTE":
            raise IsolationViolationError("PRIVATE_NOTE 禁止以 PUBLIC_GROUP 密级创建")

        cleaned_title = title.strip()
        if not cleaned_title:
            raise ValueError("文档标题不能为空")

        cleaned_public = public_content_md.strip()
        cleaned_private = private_note_md.strip()
        tags_list = [t.strip() for t in (tags or []) if t.strip()]
        raw_msg_ids = [m.strip() for m in (source_raw_msg_ids or []) if m.strip()]
        att_ids = [a.strip() for a in (source_att_ids or []) if a.strip()]
        dyn_meta = dynamic_metadata or {}
        now_iso = now_cst_iso()

        # 若整条直设为 PRIVATE_OWNER，则将内容融合至主私密文档
        main_content = cleaned_public
        if visibility_scope == "PRIVATE_OWNER" and cleaned_private:
            main_content = (
                f"{cleaned_public}\n\n## 主人私密批注\n\n{cleaned_private}".strip()
                if cleaned_public
                else cleaned_private
            )

        with self.core_db.session() as session:
            explicit_gid = str(group_id or "").strip()
            explicit_pid = str(profile_id or "").strip()
            prof = None
            if explicit_pid and explicit_pid != "GLOBAL_OWNER":
                prof = session.execute(
                    text(
                        "SELECT id, agent_id, qq_group_id, project_id, active_phase "
                        "FROM group_profiles WHERE id = :pid LIMIT 1"
                    ),
                    {"pid": explicit_pid},
                ).mappings().first()
            elif explicit_gid and explicit_gid != "GLOBAL_OWNER":
                prof = session.execute(
                    text(
                        "SELECT id, agent_id, qq_group_id, project_id, active_phase "
                        "FROM group_profiles WHERE qq_group_id = :gid AND id != 'GLOBAL_OWNER' LIMIT 1"
                    ),
                    {"gid": explicit_gid},
                ).mappings().first()
            if prof is None:
                prof = session.execute(
                    text(
                        "SELECT id, agent_id, qq_group_id, project_id, active_phase "
                        "FROM group_profiles WHERE id = :pid"
                    ),
                    {"pid": DEFAULT_PROFILE_ID},
                ).mappings().first()
            resolved_profile_id = str(prof["id"]) if prof else DEFAULT_PROFILE_ID
            agent_id = str(prof["agent_id"]) if prof else DEFAULT_AGENT_ID
            resolved_gid = explicit_gid or (str(prof["qq_group_id"] or "") if prof else "")
            group_id = resolved_gid if visibility_scope == "PUBLIC_GROUP" else ""
            project_id = str(prof["project_id"]) if prof else "proj_default"
            active_phase = str(prof["active_phase"]) if prof else "INCUBATION"

            target_id = _validate_doc_id(doc_id) if doc_id is not None else _make_doc_id("doc")
            existing = session.execute(
                text(
                    "SELECT id, status, visibility_scope, doc_kind, updated_at "
                    "FROM kb_documents WHERE id = :id"
                ),
                {"id": target_id},
            ).mappings().first()

            if existing is not None:
                if (
                    expected_updated_at is not None
                    and str(existing["updated_at"]) != expected_updated_at
                ):
                    raise ConcurrencyConflictError(
                        target_id, expected_updated_at, str(existing["updated_at"])
                    )
                if existing["doc_kind"] == "PRIVATE_NOTE" and (
                    doc_kind != "PRIVATE_NOTE" or visibility_scope != "PRIVATE_OWNER"
                ):
                    raise IsolationViolationError("PRIVATE_NOTE 禁止修改类型或提权为公开文档")
                if existing["visibility_scope"] != visibility_scope:
                    raise IsolationViolationError(
                        "禁止通过保存接口直接变更密级，请使用 migrate-visibility 接口执行原子迁移"
                    )

            if existing is None:
                session.execute(
                    text(
                        """
                        INSERT INTO kb_documents (
                            id, agent_id, profile_id, group_id, project_id, phase,
                            visibility_scope, doc_kind, parent_doc_id, title, content_md,
                            topic_name, tags_json, maturity_status, dynamic_metadata_json,
                            proposer_qq_id, source_raw_msg_ids_json, source_att_ids_json,
                            sync_external_enabled, pipeline_step, chunk_strategy_id,
                            chunk_strategy_version, status, current_version, created_at, updated_at
                        ) VALUES (
                            :id, :agent_id, :profile_id, :group_id, :project_id, :phase,
                            :scope, :doc_kind, NULL, :title, :content,
                            :topic, :tags, :maturity, :dyn_meta,
                            :proposer, :raw_ids, :att_ids,
                            :sync_ext, 3, :strat_id,
                            :strat_ver, 'DRAFT', 1, :now_iso, :now_iso
                        )
                        """
                    ),
                    {
                        "id": target_id,
                        "agent_id": agent_id,
                        "profile_id": resolved_profile_id,
                        "group_id": group_id,
                        "project_id": project_id,
                        "phase": active_phase,
                        "scope": visibility_scope,
                        "doc_kind": doc_kind,
                        "title": cleaned_title,
                        "content": main_content,
                        "topic": topic_name.strip(),
                        "tags": json.dumps(tags_list, ensure_ascii=False),
                        "maturity": maturity_status,
                        "dyn_meta": json.dumps(dyn_meta, ensure_ascii=False),
                        "proposer": proposer_qq_id,
                        "raw_ids": json.dumps(raw_msg_ids, ensure_ascii=False),
                        "att_ids": json.dumps(att_ids, ensure_ascii=False),
                        "sync_ext": 1 if sync_external_enabled else 0,
                        "strat_id": chunk_strategy_id,
                        "strat_ver": chunk_strategy_version,
                        "now_iso": now_iso,
                    },
                )
            else:
                session.execute(
                    text(
                        """
                        UPDATE kb_documents
                        SET doc_kind = :doc_kind,
                            title = :title,
                            content_md = :content,
                            topic_name = :topic,
                            tags_json = :tags,
                            maturity_status = :maturity,
                            dynamic_metadata_json = :dyn_meta,
                            proposer_qq_id = COALESCE(:proposer, proposer_qq_id),
                            source_raw_msg_ids_json = :raw_ids,
                            source_att_ids_json = :att_ids,
                            sync_external_enabled = :sync_ext,
                            auto_saved_draft_json = NULL,
                            pipeline_step = CASE WHEN status = 'PUBLISHED' THEN 5 ELSE 3 END,
                            chunk_strategy_id = :strat_id,
                            chunk_strategy_version = :strat_ver,
                            updated_at = :now_iso
                        WHERE id = :id
                        """
                    ),
                    {
                        "id": target_id,
                        "doc_kind": doc_kind,
                        "title": cleaned_title,
                        "content": main_content,
                        "topic": topic_name.strip(),
                        "tags": json.dumps(tags_list, ensure_ascii=False),
                        "maturity": maturity_status,
                        "dyn_meta": json.dumps(dyn_meta, ensure_ascii=False),
                        "proposer": proposer_qq_id,
                        "raw_ids": json.dumps(raw_msg_ids, ensure_ascii=False),
                        "att_ids": json.dumps(att_ids, ensure_ascii=False),
                        "sync_ext": 1 if sync_external_enabled else 0,
                        "strat_id": chunk_strategy_id,
                        "strat_ver": chunk_strategy_version,
                        "now_iso": now_iso,
                    },
                )

            if raw_msg_ids:
                ph = ",".join(f":rm_{i}" for i in range(len(raw_msg_ids)))
                rm_params = {f"rm_{i}": mid for i, mid in enumerate(raw_msg_ids)}
                rm_params["now_iso"] = now_iso
                session.execute(
                    text(
                        f"UPDATE raw_messages SET status = 'IN_CLEANING', updated_at = :now_iso "
                        f"WHERE id IN ({ph}) AND status IN ('UNPROCESSED', 'AI_SCREENED')"
                    ),
                    rm_params,
                )

        # 同源双轨子文档 PRIVATE_NOTE 管理（事务外按需清理）
        existing_children = self._get_child_private_notes(target_id)
        if visibility_scope == "PUBLIC_GROUP" and cleaned_private:
            note_title = f"[私密批注] {cleaned_title}"
            with self.core_db.session() as session:
                if existing_children:
                    child_id = str(existing_children[0]["id"])
                    session.execute(
                        text(
                            """
                            UPDATE kb_documents
                            SET title = :title,
                                content_md = :content,
                                topic_name = :topic,
                                tags_json = :tags,
                                source_raw_msg_ids_json = :raw_ids,
                                source_att_ids_json = :att_ids,
                                sync_external_enabled = :sync_ext,
                                auto_saved_draft_json = NULL,
                                chunk_strategy_id = :strat_id,
                                chunk_strategy_version = :strat_ver,
                                updated_at = :now_iso
                            WHERE id = :cid
                            """
                        ),
                        {
                            "cid": child_id,
                            "title": note_title,
                            "content": cleaned_private,
                            "topic": topic_name.strip(),
                            "tags": json.dumps(tags_list, ensure_ascii=False),
                            "raw_ids": json.dumps(raw_msg_ids, ensure_ascii=False),
                            "att_ids": json.dumps(att_ids, ensure_ascii=False),
                            "sync_ext": 1 if sync_external_enabled else 0,
                            "strat_id": chunk_strategy_id,
                            "strat_ver": chunk_strategy_version,
                            "now_iso": now_iso,
                        },
                    )
                else:
                    child_id = _make_doc_id("pnote")
                    session.execute(
                        text(
                            """
                            INSERT INTO kb_documents (
                                id, agent_id, profile_id, group_id, project_id, phase,
                                visibility_scope, doc_kind, parent_doc_id, title, content_md,
                                topic_name, tags_json, maturity_status, dynamic_metadata_json,
                                proposer_qq_id, source_raw_msg_ids_json, source_att_ids_json,
                                sync_external_enabled, pipeline_step, chunk_strategy_id,
                                chunk_strategy_version, status, current_version, created_at, updated_at
                            ) VALUES (
                                :id, :agent_id, :profile_id, '', :project_id, :phase,
                                'PRIVATE_OWNER', 'PRIVATE_NOTE', :pid, :title, :content,
                                :topic, :tags, :maturity, :dyn_meta,
                                :proposer, :raw_ids, :att_ids,
                                :sync_ext, 3, :strat_id,
                                :strat_ver, 'DRAFT', 1, :now_iso, :now_iso
                            )
                            """
                        ),
                        {
                            "id": child_id,
                            "agent_id": agent_id,
                            "profile_id": DEFAULT_PROFILE_ID,
                            "project_id": project_id,
                            "phase": active_phase,
                            "pid": target_id,
                            "title": note_title,
                            "content": cleaned_private,
                            "topic": topic_name.strip(),
                            "tags": json.dumps(tags_list, ensure_ascii=False),
                            "maturity": maturity_status,
                            "dyn_meta": json.dumps(dyn_meta, ensure_ascii=False),
                            "proposer": proposer_qq_id,
                            "raw_ids": json.dumps(raw_msg_ids, ensure_ascii=False),
                            "att_ids": json.dumps(att_ids, ensure_ascii=False),
                            "sync_ext": 1 if sync_external_enabled else 0,
                            "strat_id": chunk_strategy_id,
                            "strat_ver": chunk_strategy_version,
                            "now_iso": now_iso,
                        },
                    )
        elif existing_children:
            # 私密批注被清空或主文档转为纯私密时，彻底清除多余的 PRIVATE_NOTE 子文档
            for child in existing_children:
                self.hard_purge_document(str(child["id"]), cascade_private_children=True)

        return self.get_document_detail(target_id)  # type: ignore[return-value]

    def autosave_draft(
        self,
        doc_id: str,
        draft_payload: dict[str, Any],
        *,
        expected_updated_at: str | None = None,
    ) -> dict[str, Any]:
        """FR-03 浏览器刷新防丢暂存（0-Token；不触发切片或外推）。"""
        doc = self._get_doc_row(doc_id)
        if doc is None:
            raise ValueError(f"未找到知识库文档: {doc_id}")
        if (
            expected_updated_at is not None
            and str(doc["updated_at"]) != expected_updated_at
        ):
            raise ConcurrencyConflictError(doc_id, expected_updated_at, str(doc["updated_at"]))
        now_iso = _next_monotonic_cst_iso(str(doc["updated_at"]))

        # 若存在独立 PRIVATE_NOTE 子文档或主文档为公开文档，严格隔离私密草稿，绝不混入 PUBLIC_GROUP 行
        children = self._get_child_private_notes(doc_id)
        public_draft = {k: v for k, v in draft_payload.items() if k != "private_note_md"}
        private_draft_val = draft_payload.get("private_note_md")

        with self.core_db.session() as session:
            if private_draft_val is not None:
                if doc["visibility_scope"] == "PRIVATE_OWNER":
                    public_draft["private_note_md"] = private_draft_val
                elif children:
                    session.execute(
                        text(
                            "UPDATE kb_documents SET auto_saved_draft_json = :draft, updated_at = :ts "
                            "WHERE id = :cid"
                        ),
                        {
                            "draft": json.dumps(
                                {"private_note_md": private_draft_val}, ensure_ascii=False
                            ),
                            "ts": now_iso,
                            "cid": children[0]["id"],
                        },
                    )
                elif str(private_draft_val).strip():
                    child_id = _make_doc_id("pnote")
                    session.execute(
                        text(
                            """
                            INSERT INTO kb_documents (
                                id, agent_id, profile_id, group_id, project_id, phase,
                                visibility_scope, doc_kind, parent_doc_id, title, content_md,
                                auto_saved_draft_json, topic_name, tags_json, maturity_status,
                                dynamic_metadata_json, proposer_qq_id, source_raw_msg_ids_json,
                                source_att_ids_json, sync_external_enabled, pipeline_step,
                                chunk_strategy_id, chunk_strategy_version, status, current_version,
                                created_at, updated_at
                            ) VALUES (
                                :id, :agent_id, :profile_id, '', :project_id, :phase,
                                'PRIVATE_OWNER', 'PRIVATE_NOTE', :pid, :title, '',
                                :draft, :topic, '[]', :maturity,
                                '{}', :proposer, '[]',
                                '[]', :sync_ext, 3,
                                :strat_id, :strat_ver, 'DRAFT', 1,
                                :ts, :ts
                            )
                            """
                        ),
                        {
                            "id": child_id,
                            "agent_id": doc["agent_id"],
                            "profile_id": doc["profile_id"],
                            "project_id": doc["project_id"],
                            "phase": doc["phase"],
                            "pid": doc_id,
                            "title": f"[私密批注] {doc['title']}",
                            "draft": json.dumps(
                                {"private_note_md": private_draft_val}, ensure_ascii=False
                            ),
                            "topic": doc["topic_name"],
                            "maturity": doc["maturity_status"],
                            "proposer": doc["proposer_qq_id"],
                            "sync_ext": doc["sync_external_enabled"],
                            "strat_id": doc["chunk_strategy_id"],
                            "strat_ver": doc["chunk_strategy_version"],
                            "ts": now_iso,
                        },
                    )

            if expected_updated_at is not None:
                res = session.execute(
                    text(
                        "UPDATE kb_documents SET auto_saved_draft_json = :draft, updated_at = :ts "
                        "WHERE id = :id AND updated_at = :expected_ts"
                    ),
                    {
                        "draft": json.dumps(public_draft, ensure_ascii=False),
                        "ts": now_iso,
                        "id": doc_id,
                        "expected_ts": expected_updated_at,
                    },
                )
                if not res.rowcount:
                    latest = session.execute(
                        text("SELECT updated_at FROM kb_documents WHERE id = :id"),
                        {"id": doc_id},
                    ).scalar_one()
                    raise ConcurrencyConflictError(doc_id, expected_updated_at, str(latest))
            else:
                session.execute(
                    text(
                        "UPDATE kb_documents SET auto_saved_draft_json = :draft, updated_at = :ts "
                        "WHERE id = :id"
                    ),
                    {
                        "draft": json.dumps(public_draft, ensure_ascii=False),
                        "ts": now_iso,
                        "id": doc_id,
                    },
                )
        return {"doc_id": doc_id, "saved_at": now_iso, "auto_saved_draft": draft_payload}

    async def publish_document(
        self,
        doc_id: str,
        *,
        chunk_config: ChunkConfig | None = None,
        change_summary: str = "",
    ) -> dict[str, Any]:
        """定稿发布同源双轨文档（按 doc_id 加锁防并发重嵌 + 双轨全成功才翻 PUBLISHED）。"""
        lock = self._publish_locks.setdefault(doc_id, asyncio.Lock())
        async with lock:
            main_doc = self._get_doc_row(doc_id)
            if main_doc is None:
                raise ValueError(f"未找到知识库文档: {doc_id}")
            if main_doc["status"] == "RECYCLE_BIN":
                raise ValueError("回收站中的文档不可直接发布，请先恢复")

            children = self._get_child_private_notes(doc_id)
            targets = [main_doc, *children]

            prepared: list[tuple[dict[str, Any], ChunkConfig, list[Any]]] = []
            for doc in targets:
                tid = str(doc["id"])
                content_md = str(doc["content_md"] or "").strip()
                if not content_md:
                    raise ValueError(f"文档 {tid} 正文为空，无法发布入库")
                cfg = chunk_config or self.chunker.resolve_config(
                    str(doc.get("chunk_strategy_id") or "default_paragraph"),
                    version=str(doc.get("chunk_strategy_version") or "v1"),
                )
                pieces = self.chunker.chunk(content_md, cfg)
                if not pieces:
                    raise ValueError(f"文档 {tid} 切片结果为空")
                prepared.append((doc, cfg, pieces))

            # 1. 先批量完成双轨向量化写入；任何一轨失败（如熔断）立即回滚已插入的本轮新切片
            indexed: list[tuple[dict[str, Any], ChunkConfig, Any]] = []
            try:
                for doc, cfg, pieces in prepared:
                    embed_res = await self.embedder.index_chunks(
                        doc_id=str(doc["id"]),
                        visibility_scope=doc["visibility_scope"],
                        pieces=pieces,
                        agent_id=str(doc["agent_id"]),
                        profile_id=str(doc["profile_id"]),
                        group_id=str(doc["group_id"]),
                        project_id=str(doc["project_id"]),
                        phase=str(doc["phase"]),
                        chunk_strategy_version=cfg.version,
                        module_name="EMBEDDING",
                    )
                    indexed.append((doc, cfg, embed_res))
            except Exception:
                for doc, _cfg, embed_res in indexed:
                    self._rollback_new_chunks(
                        embed_res.chunk_ids, doc["visibility_scope"], embed_res.table_name
                    )
                raise

            # 2. 双轨向量均落定后，原子删旧切片/旧向量、翻 PUBLISHED、写单调版本快照与外部导出
            published_results: list[dict[str, Any]] = []
            for doc, cfg, embed_res in indexed:
                res = self._finalize_published_doc(
                    doc,
                    cfg=cfg,
                    embed_res=embed_res,
                    change_summary=change_summary,
                )
                published_results.append(res)

            detail = self.get_document_detail(doc_id) or {}
            detail["publish_results"] = published_results
            return detail

    def _rollback_new_chunks(
        self, chunk_ids: list[int], scope: VisibilityScope, table_name: str
    ) -> None:
        if not chunk_ids:
            return
        store = self._store_for(scope)
        if store.table_exists(table_name):
            store.delete_by_chunk_ids(table_name, chunk_ids)
        ph = ",".join(f":nc_{i}" for i in range(len(chunk_ids)))
        params = {f"nc_{i}": cid for i, cid in enumerate(chunk_ids)}
        with self.core_db.session() as session:
            session.execute(text(f"DELETE FROM kb_chunks WHERE id IN ({ph})"), params)
        self.registry_manager.refresh_chunk_count(scope)

    def _finalize_published_doc(
        self,
        doc: dict[str, Any],
        *,
        cfg: ChunkConfig,
        embed_res: Any,
        change_summary: str,
    ) -> dict[str, Any]:
        doc_id = str(doc["id"])
        scope: VisibilityScope = doc["visibility_scope"]
        content_md = str(doc["content_md"] or "").strip()
        new_ids = [int(cid) for cid in embed_res.chunk_ids]
        now_iso = now_cst_iso()
        raw_msg_ids: list[str] = json.loads(doc["source_raw_msg_ids_json"] or "[]")

        with self.core_db.session() as session:
            if new_ids:
                ph_new = ",".join(f":nid_{i}" for i in range(len(new_ids)))
                new_params = {f"nid_{i}": cid for i, cid in enumerate(new_ids)}
                old_rows = session.execute(
                    text(
                        f"SELECT id FROM kb_chunks WHERE doc_id = :doc_id AND id NOT IN ({ph_new})"
                    ),
                    {"doc_id": doc_id, **new_params},
                ).fetchall()
            else:
                old_rows = session.execute(
                    text("SELECT id FROM kb_chunks WHERE doc_id = :doc_id"),
                    {"doc_id": doc_id},
                ).fetchall()
            old_chunk_ids = [int(r[0]) for r in old_rows]

            if old_chunk_ids:
                ph_old = ",".join(f":oc_{i}" for i in range(len(old_chunk_ids)))
                old_params = {f"oc_{i}": cid for i, cid in enumerate(old_chunk_ids)}
                session.execute(text(f"DELETE FROM kb_chunks WHERE id IN ({ph_old})"), old_params)

            max_ver = int(
                session.execute(
                    text("SELECT COALESCE(MAX(version_no), 0) FROM kb_doc_versions WHERE doc_id = :id"),
                    {"id": doc_id},
                ).scalar_one()
            )
            new_ver = max_ver + 1

            session.execute(
                text(
                    """
                    UPDATE kb_documents
                    SET status = 'PUBLISHED',
                        pipeline_step = 5,
                        current_version = :ver,
                        chunk_strategy_id = :sid,
                        chunk_strategy_version = :sver,
                        auto_saved_draft_json = NULL,
                        updated_at = :ts
                    WHERE id = :id
                    """
                ),
                {
                    "ver": new_ver,
                    "sid": cfg.strategy_id,
                    "sver": cfg.version,
                    "ts": now_iso,
                    "id": doc_id,
                },
            )
            session.execute(
                text(
                    """
                    INSERT INTO kb_doc_versions (
                        id, doc_id, version_no, title, content_md,
                        visibility_scope, change_summary, created_at
                    ) VALUES (
                        :vid, :doc_id, :ver, :title, :content,
                        :scope, :summary, :ts
                    )
                    """
                ),
                {
                    "vid": f"dver_{uuid.uuid4().hex[:14]}",
                    "doc_id": doc_id,
                    "ver": new_ver,
                    "title": doc["title"],
                    "content": content_md,
                    "scope": scope,
                    "summary": change_summary
                    or ("首次定稿入库" if new_ver == 1 else f"更新发布 v{new_ver}"),
                    "ts": now_iso,
                },
            )
            if raw_msg_ids:
                ph = ",".join(f":rm_{i}" for i in range(len(raw_msg_ids)))
                rm_params = {f"rm_{i}": mid for i, mid in enumerate(raw_msg_ids)}
                rm_params["ts"] = now_iso
                session.execute(
                    text(
                        f"UPDATE raw_messages SET status = 'ARCHIVED_TO_KB', updated_at = :ts "
                        f"WHERE id IN ({ph})"
                    ),
                    rm_params,
                )

        if old_chunk_ids:
            self._store_for(scope).delete_by_chunk_ids(embed_res.table_name, old_chunk_ids)

        self.registry_manager.refresh_chunk_count(scope)
        self.entity_graph.sync_document_relations(doc_id)
        export_results = self._run_export_adapters(doc, now_iso=now_iso, status="PUBLISHED")
        self._cleanup_orphan_vault_assets(scope)

        return {
            "doc_id": doc_id,
            "visibility_scope": scope,
            "version_no": new_ver,
            "chunk_count": len(embed_res.chunk_ids),
            "table_name": embed_res.table_name,
            "billing": embed_res.billing,
            "exports": export_results,
        }

    def _run_export_adapters(
        self, doc: dict[str, Any], *, now_iso: str, status: str, force_feishu: bool = False
    ) -> list[dict[str, Any]]:
        doc_id = str(doc["id"])
        scope: VisibilityScope = doc["visibility_scope"]
        raw_msg_ids: list[str] = json.loads(doc["source_raw_msg_ids_json"] or "[]")
        att_ids: list[str] = json.loads(doc["source_att_ids_json"] or "[]")
        tags: list[str] = json.loads(doc["tags_json"] or "[]")
        dyn_meta: dict[str, Any] = json.loads(doc["dynamic_metadata_json"] or "{}")
        proposer_name = self._resolve_proposer_name(doc.get("proposer_qq_id"))

        export_payload = ExportDocumentPayload(
            doc_id=doc_id,
            visibility_scope=scope,
            doc_kind=str(doc["doc_kind"]),
            title=str(doc["title"]),
            content_md=str(doc["content_md"]),
            topic_name=str(doc["topic_name"]),
            tags=tags,
            maturity_status=str(doc["maturity_status"]),
            proposer_name=proposer_name,
            source_raw_msg_ids=raw_msg_ids,
            source_att_ids=att_ids,
            dynamic_metadata=dyn_meta,
            sync_external_enabled=bool(doc["sync_external_enabled"]),
            phase=str(doc["phase"]),
            status=status,
            created_at=str(doc["created_at"]),
            updated_at=now_iso,
            parent_doc_id=doc.get("parent_doc_id"),
        )
        results = []
        for adapter in self.export_registry.all_adapters():
            if (
                force_feishu
                and adapter.adapter_name == "feishu_wiki"
                and hasattr(adapter, "sync_service")
            ):
                results.append(adapter.sync_service.enqueue_export(export_payload, force=True))
            else:
                results.append(adapter.export_document(export_payload))
        return [
            {
                "adapter": r.adapter_name,
                "sync_status": r.sync_status,
                "external_space_id": r.external_space_id,
                "external_node_id": r.external_node_id,
                "exported_assets": r.exported_assets,
                "error": r.error,
            }
            for r in results
        ]

    def retry_export(self, doc_id: str) -> list[dict[str, Any]]:
        """手动重试或触发单条知识库文档外部同步导出。"""
        doc = self._get_doc_row(doc_id)
        if doc is None:
            raise ValueError(f"未找到知识库文档: {doc_id}")
        if doc["status"] == "RECYCLE_BIN":
            raise ValueError("回收站中的文档禁止执行外部导出")
        if doc["status"] == "DRAFT":
            raise ValueError("草稿状态文档尚未定稿发布，禁止直接外部导出")
        return self._run_export_adapters(
            doc, now_iso=now_cst_iso(), status=str(doc["status"]), force_feishu=True
        )

    def get_document_detail(self, doc_id: str) -> dict[str, Any] | None:
        """融合返回主文档、关联 PRIVATE_NOTE 私密批注、版本历史与同步状态（仅供鉴权后台）。"""
        doc = self._get_doc_row(doc_id)
        if doc is None:
            return None

        children = self._get_child_private_notes(doc_id)
        private_note = children[0] if children else None

        with self.core_db.session() as session:
            ver_rows = session.execute(
                text(
                    "SELECT id, version_no, title, visibility_scope, change_summary, created_at "
                    "FROM kb_doc_versions WHERE doc_id = :id ORDER BY version_no DESC"
                ),
                {"id": doc_id},
            ).mappings().all()
            sync_rows = session.execute(
                text(
                    "SELECT id, adapter_name, visibility_scope, external_space_id, "
                    "external_node_id, sync_status, retry_count, last_error, synced_at, updated_at "
                    "FROM external_sync_mappings WHERE doc_id = :id"
                ),
                {"id": doc_id},
            ).mappings().all()
            chunk_cnt = int(
                session.execute(
                    text("SELECT COUNT(*) FROM kb_chunks WHERE doc_id = :id AND is_active = 1"),
                    {"id": doc_id},
                ).scalar_one()
            )

        draft_obj = json.loads(doc["auto_saved_draft_json"]) if doc.get("auto_saved_draft_json") else None
        if private_note and private_note.get("auto_saved_draft_json"):
            child_draft = json.loads(private_note["auto_saved_draft_json"])
            draft_obj = {**(draft_obj or {}), **child_draft}

        return {
            "id": doc["id"],
            "visibility_scope": doc["visibility_scope"],
            "doc_kind": doc["doc_kind"],
            "parent_doc_id": doc["parent_doc_id"],
            "title": doc["title"],
            "public_content_md": doc["content_md"],
            "private_note_md": private_note["content_md"] if private_note else "",
            "private_note_doc_id": private_note["id"] if private_note else None,
            "private_note_status": private_note["status"] if private_note else None,
            "auto_saved_draft": draft_obj,
            "topic_name": doc["topic_name"],
            "tags": json.loads(doc["tags_json"] or "[]"),
            "maturity_status": doc["maturity_status"],
            "dynamic_metadata": json.loads(doc["dynamic_metadata_json"] or "{}"),
            "proposer_qq_id": doc["proposer_qq_id"],
            "source_raw_msg_ids": json.loads(doc["source_raw_msg_ids_json"] or "[]"),
            "source_att_ids": json.loads(doc["source_att_ids_json"] or "[]"),
            "sync_external_enabled": bool(doc["sync_external_enabled"]),
            "pipeline_step": int(doc["pipeline_step"]),
            "chunk_strategy_id": doc["chunk_strategy_id"],
            "chunk_strategy_version": doc["chunk_strategy_version"],
            "status": doc["status"],
            "current_version": int(doc["current_version"]),
            "active_chunk_count": chunk_cnt,
            "versions": [dict(v) for v in ver_rows],
            "external_syncs": [dict(s) for s in sync_rows],
            "deleted_at": doc["deleted_at"],
            "purge_after_at": doc["purge_after_at"],
            "created_at": doc["created_at"],
            "updated_at": doc["updated_at"],
        }

    def _build_document_where(
        self,
        *,
        visibility_scope: str | None = None,
        status: str | None = None,
        doc_kind: str | None = None,
        topic_name: str | None = None,
        maturity_status: str | None = None,
        phase: str | None = None,
        sync_status: str | None = None,
        include_recycle_bin: bool = False,
        q: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        conditions = ["1=1"]
        params: dict[str, Any] = {}
        if visibility_scope:
            conditions.append("visibility_scope = :scope")
            params["scope"] = visibility_scope
        if status:
            conditions.append("status = :st")
            params["st"] = status
        elif not include_recycle_bin:
            conditions.append("status != 'RECYCLE_BIN'")
        if doc_kind:
            conditions.append("doc_kind = :dk")
            params["dk"] = doc_kind
        if topic_name:
            conditions.append("topic_name = :topic")
            params["topic"] = topic_name
        if maturity_status:
            conditions.append("maturity_status = :mat")
            params["mat"] = maturity_status
        if phase:
            conditions.append("phase = :ph")
            params["ph"] = phase
        if sync_status:
            conditions.append(
                "EXISTS (SELECT 1 FROM external_sync_mappings m "
                "WHERE m.doc_id = kb_documents.id AND m.adapter_name = 'feishu_wiki' "
                "AND m.sync_status = :sync_st)"
            )
            params["sync_st"] = sync_status
        if q and q.strip():
            conditions.append("(title LIKE :q_like OR topic_name LIKE :q_like)")
            params["q_like"] = f"%{q.strip()}%"
        return " AND ".join(conditions), params

    def count_documents(
        self,
        *,
        visibility_scope: str | None = None,
        status: str | None = None,
        doc_kind: str | None = None,
        topic_name: str | None = None,
        maturity_status: str | None = None,
        phase: str | None = None,
        sync_status: str | None = None,
        include_recycle_bin: bool = False,
        q: str | None = None,
    ) -> int:
        where_sql, params = self._build_document_where(
            visibility_scope=visibility_scope,
            status=status,
            doc_kind=doc_kind,
            topic_name=topic_name,
            maturity_status=maturity_status,
            phase=phase,
            sync_status=sync_status,
            include_recycle_bin=include_recycle_bin,
            q=q,
        )
        with self.core_db.session() as session:
            val = session.execute(
                text(f"SELECT COUNT(*) FROM kb_documents WHERE {where_sql}"), params
            ).scalar_one()
        return int(val or 0)

    def get_document_chunks(
        self, doc_id: str, *, include_private_note_chunks: bool = True
    ) -> dict[str, Any] | None:
        """0-Token 查询指定文档及其同源私密批注的已切片明细。"""
        doc = self._get_doc_row(doc_id)
        if doc is None:
            return None
        doc_ids = [doc_id]
        if include_private_note_chunks:
            doc_ids.extend(str(c["id"]) for c in self._get_child_private_notes(doc_id))
        placeholders = ",".join(f":did_{i}" for i in range(len(doc_ids)))
        params = {f"did_{i}": did for i, did in enumerate(doc_ids)}
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT id, chunk_uid, doc_id, visibility_scope, chunk_index, content,
                           token_count, char_start, char_end, chunk_strategy_version,
                           is_active, created_at
                    FROM kb_chunks
                    WHERE doc_id IN ({placeholders}) AND is_active = 1
                    ORDER BY CASE WHEN doc_id = :main_id THEN 0 ELSE 1 END, chunk_index ASC
                    """
                ),
                {**params, "main_id": doc_id},
            ).mappings().all()
        items = []
        for r in rows:
            d = dict(r)
            d["id"] = int(d["id"])
            d["chunk_index"] = int(d["chunk_index"])
            d["token_count"] = int(d["token_count"])
            d["is_active"] = bool(d["is_active"])
            items.append(d)
        return {"doc_id": doc_id, "chunks": items, "count": len(items)}

    def list_documents(
        self,
        *,
        visibility_scope: str | None = None,
        status: str | None = None,
        doc_kind: str | None = None,
        topic_name: str | None = None,
        maturity_status: str | None = None,
        phase: str | None = None,
        sync_status: str | None = None,
        include_recycle_bin: bool = False,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """多维检索知识库文档摘要列表（绝不返回 auto_saved_draft_json）。"""
        where_sql, params = self._build_document_where(
            visibility_scope=visibility_scope,
            status=status,
            doc_kind=doc_kind,
            topic_name=topic_name,
            maturity_status=maturity_status,
            phase=phase,
            sync_status=sync_status,
            include_recycle_bin=include_recycle_bin,
            q=q,
        )
        params["limit"] = limit
        params["offset"] = offset
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT id, visibility_scope, doc_kind, parent_doc_id, title,
                           topic_name, tags_json, maturity_status, sync_external_enabled,
                           phase, pipeline_step, chunk_strategy_id, status, current_version,
                           deleted_at, purge_after_at, created_at, updated_at,
                           (SELECT m.sync_status FROM external_sync_mappings m
                            WHERE m.doc_id = kb_documents.id AND m.adapter_name = 'feishu_wiki'
                            LIMIT 1) AS feishu_sync_status,
                           (SELECT m.last_error FROM external_sync_mappings m
                            WHERE m.doc_id = kb_documents.id AND m.adapter_name = 'feishu_wiki'
                            LIMIT 1) AS feishu_last_error,
                           (SELECT m.synced_at FROM external_sync_mappings m
                            WHERE m.doc_id = kb_documents.id AND m.adapter_name = 'feishu_wiki'
                            LIMIT 1) AS feishu_synced_at,
                           (SELECT m.external_node_id FROM external_sync_mappings m
                            WHERE m.doc_id = kb_documents.id AND m.adapter_name = 'feishu_wiki'
                            LIMIT 1) AS feishu_node_id
                    FROM kb_documents
                    WHERE {where_sql}
                    ORDER BY updated_at DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                params,
            ).mappings().all()

        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["tags"] = json.loads(item.pop("tags_json") or "[]")
            item["sync_external_enabled"] = bool(item["sync_external_enabled"])
            results.append(item)
        return results

    def deprecate_document(
        self,
        doc_id: str,
        *,
        reason: str = "",
        superseded_by_doc_id: str | None = None,
    ) -> dict[str, Any]:
        """标记文档为 DEPRECATED，同步清理向量与 FTS5 避免挤占召回槽位（保留版本溯源）。"""
        doc = self._get_doc_row(doc_id)
        if doc is None:
            raise ValueError(f"未找到知识库文档: {doc_id}")
        scope: VisibilityScope = doc["visibility_scope"]
        now_iso = now_cst_iso()
        self._remove_doc_vectors_and_fts(doc_id, scope)
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    UPDATE kb_documents
                    SET status = 'DEPRECATED',
                        deprecated_reason = :reason,
                        superseded_by_doc_id = :sup_id,
                        updated_at = :ts
                    WHERE id = :id
                    """
                ),
                {
                    "reason": reason.strip() or None,
                    "sup_id": superseded_by_doc_id,
                    "ts": now_iso,
                    "id": doc_id,
                },
            )
            session.execute(
                text("UPDATE kb_chunks SET is_active = 0 WHERE doc_id = :id"),
                {"id": doc_id},
            )
        self.registry_manager.refresh_chunk_count(scope)
        self.entity_graph.delete_document_relations(doc_id)
        if bool(doc["sync_external_enabled"]):
            updated_doc = self._get_doc_row(doc_id) or doc
            self._run_export_adapters(updated_doc, now_iso=now_iso, status="DEPRECATED")
        return self.get_document_detail(doc_id)  # type: ignore[return-value]

    async def migrate_visibility(
        self,
        doc_id: str,
        target_scope: VisibilityScope,
        *,
        confirm_upgrade: bool = False,
    ) -> dict[str, Any]:
        """原子密级升降级迁移（同维度支持 0-Token 无损迁移；降级强制返回 external_trace_warning）。"""
        doc = self._get_doc_row(doc_id)
        if doc is None:
            raise ValueError(f"未找到知识库文档: {doc_id}")
        if doc["doc_kind"] == "PRIVATE_NOTE":
            raise IsolationViolationError("PRIVATE_NOTE 属于强隔离私密批注，禁止直接调整密级")

        old_scope: VisibilityScope = doc["visibility_scope"]
        if old_scope == target_scope:
            return {
                "doc_id": doc_id,
                "old_scope": old_scope,
                "new_scope": target_scope,
                "external_trace_warning": False,
                "zero_token_migrated": True,
            }

        if old_scope == "PRIVATE_OWNER" and target_scope == "PUBLIC_GROUP" and not confirm_upgrade:
            raise ApprovalRequiredError(
                "私密升格为公开将使内容进入群聊白名单，必须显式传入 confirm_upgrade=True"
            )

        with self.core_db.session() as session:
            all_chunk_rows = session.execute(
                text(
                    "SELECT id, is_active FROM kb_chunks WHERE doc_id = :id ORDER BY chunk_index ASC"
                ),
                {"id": doc_id},
            ).mappings().all()

        all_chunk_ids = [int(r["id"]) for r in all_chunk_rows]
        active_chunk_ids = [int(r["id"]) for r in all_chunk_rows if int(r["is_active"]) == 1]
        zero_token_migrated = True
        now_iso = now_cst_iso()

        if active_chunk_ids:
            src_reg = self.registry_manager.get_active_registry(old_scope)
            dst_reg = self.registry_manager.get_active_registry(target_scope)
            src_store = self._store_for(old_scope)
            dst_store = self._store_for(target_scope)

            can_copy_blob = (
                src_reg is not None
                and dst_reg is not None
                and str(src_reg["embed_model_id"]) == str(dst_reg["embed_model_id"])
                and int(src_reg["embed_dim"]) == int(dst_reg["embed_dim"])
            )
            blobs = (
                src_store.fetch_vectors_by_chunk_ids(str(src_reg["table_name"]), active_chunk_ids)
                if (can_copy_blob and src_reg)
                else {}
            )

            if can_copy_blob and dst_reg and len(blobs) == len(active_chunk_ids):
                dst_table = str(dst_reg["table_name"])
                dst_store.ensure_table(dst_table, int(dst_reg["embed_dim"]))
                dst_store.upsert_vector_blobs_batch(
                    dst_table, [(cid, blobs[cid]) for cid in active_chunk_ids]
                )
                try:
                    with self.core_db.session() as session:
                        session.execute(
                            text(
                                "UPDATE kb_chunks SET visibility_scope = :new_sc WHERE doc_id = :doc_id"
                            ),
                            {"new_sc": target_scope, "doc_id": doc_id},
                        )
                        session.execute(
                            text(
                                "UPDATE kb_chunks_fts SET visibility_scope = :new_sc WHERE doc_id = :doc_id"
                            ),
                            {"new_sc": target_scope, "doc_id": doc_id},
                        )
                        session.execute(
                            text(
                                "UPDATE kb_documents SET visibility_scope = :new_sc, updated_at = :ts "
                                "WHERE id = :doc_id"
                            ),
                            {"new_sc": target_scope, "ts": now_iso, "doc_id": doc_id},
                        )
                except Exception:
                    dst_store.delete_by_chunk_ids(dst_table, active_chunk_ids)
                    raise
                if src_reg:
                    src_store.delete_by_chunk_ids(str(src_reg["table_name"]), all_chunk_ids)
            else:
                zero_token_migrated = False
                pieces = self.chunker.chunk(
                    str(doc["content_md"]),
                    self.chunker.resolve_config(
                        str(doc["chunk_strategy_id"]),
                        version=str(doc["chunk_strategy_version"]),
                    ),
                )
                embed_res = await self.embedder.index_chunks(
                    doc_id=doc_id,
                    visibility_scope=target_scope,
                    pieces=pieces,
                    agent_id=str(doc["agent_id"]),
                    profile_id=str(doc["profile_id"]),
                    group_id=str(doc["group_id"]),
                    project_id=str(doc["project_id"]),
                    phase=str(doc["phase"]),
                    chunk_strategy_version=str(doc["chunk_strategy_version"]),
                    module_name="REINDEX",
                )
                ph = ",".join(f":oc_{i}" for i in range(len(all_chunk_ids)))
                params = {f"oc_{i}": cid for i, cid in enumerate(all_chunk_ids)}
                try:
                    with self.core_db.session() as session:
                        session.execute(text(f"DELETE FROM kb_chunks WHERE id IN ({ph})"), params)
                        session.execute(
                            text(
                                "UPDATE kb_documents SET visibility_scope = :new_sc, updated_at = :ts "
                                "WHERE id = :doc_id"
                            ),
                            {"new_sc": target_scope, "ts": now_iso, "doc_id": doc_id},
                        )
                except Exception:
                    self._rollback_new_chunks(
                        embed_res.chunk_ids, target_scope, embed_res.table_name
                    )
                    raise
                if src_reg:
                    src_store.delete_by_chunk_ids(str(src_reg["table_name"]), all_chunk_ids)
        else:
            with self.core_db.session() as session:
                if all_chunk_ids:
                    session.execute(
                        text("UPDATE kb_chunks SET visibility_scope = :new_sc WHERE doc_id = :doc_id"),
                        {"new_sc": target_scope, "doc_id": doc_id},
                    )
                session.execute(
                    text(
                        "UPDATE kb_documents SET visibility_scope = :new_sc, updated_at = :ts "
                        "WHERE id = :doc_id"
                    ),
                    {"new_sc": target_scope, "ts": now_iso, "doc_id": doc_id},
                )

        for adapter in self.export_registry.all_adapters():
            adapter.delete_document(doc_id, old_scope)
        self._cleanup_orphan_vault_assets(old_scope)

        if doc["status"] == "PUBLISHED" and bool(doc["sync_external_enabled"]):
            updated_doc = self._get_doc_row(doc_id)
            if updated_doc:
                self._run_export_adapters(updated_doc, now_iso=now_iso, status="PUBLISHED")

        self.registry_manager.refresh_chunk_count(old_scope)
        self.registry_manager.refresh_chunk_count(target_scope)
        self.entity_graph.migrate_document_scope(doc_id, target_scope)
        if doc["status"] == "PUBLISHED":
            self.entity_graph.sync_document_relations(doc_id)

        return {
            "doc_id": doc_id,
            "old_scope": old_scope,
            "new_scope": target_scope,
            "external_trace_warning": (old_scope == "PUBLIC_GROUP" and target_scope == "PRIVATE_OWNER"),
            "warning_message": (
                "已从公开库/目录/向量集撤回；请注意历史若曾同步到外部协同空间，外部可能已有浏览留痕。"
                if (old_scope == "PUBLIC_GROUP" and target_scope == "PRIVATE_OWNER")
                else ""
            ),
            "zero_token_migrated": zero_token_migrated,
        }

    def soft_delete_to_recycle_bin(self, doc_id: str) -> dict[str, Any]:
        """软删除入 30 天回收站，立即退出所有向量/FTS5 检索并下线外部本地副本。"""
        doc = self._get_doc_row(doc_id)
        if doc is None:
            raise ValueError(f"未找到知识库文档: {doc_id}")

        children = self._get_child_private_notes(doc_id)
        targets = [doc, *children]
        now_iso = now_cst_iso()
        purge_at = cst_plus_days_iso(30)
        affected_scopes: set[VisibilityScope] = set()

        for target in targets:
            tid = str(target["id"])
            scope: VisibilityScope = target["visibility_scope"]
            affected_scopes.add(scope)
            self._remove_doc_vectors_and_fts(tid, scope)
            for adapter in self.export_registry.all_adapters():
                adapter.delete_document(tid, scope)
            with self.core_db.session() as session:
                session.execute(
                    text(
                        """
                        UPDATE kb_documents
                        SET status = 'RECYCLE_BIN',
                            deleted_at = :del_at,
                            purge_after_at = :purge_at,
                            updated_at = :del_at
                        WHERE id = :id
                        """
                    ),
                    {"del_at": now_iso, "purge_at": purge_at, "id": tid},
                )
                session.execute(
                    text("UPDATE kb_chunks SET is_active = 0 WHERE doc_id = :id"),
                    {"id": tid},
                )

        for sc in affected_scopes:
            self._cleanup_orphan_vault_assets(sc)
            self.registry_manager.refresh_chunk_count(sc)
        for target in targets:
            self.entity_graph.delete_document_relations(str(target["id"]))

        return {
            "doc_id": doc_id,
            "recycled_doc_ids": [str(t["id"]) for t in targets],
            "status": "RECYCLE_BIN",
            "deleted_at": now_iso,
            "purge_after_at": purge_at,
        }

    async def restore_from_recycle_bin(
        self, doc_id: str, *, republish: bool = False
    ) -> dict[str, Any]:
        """从 30 天回收站恢复文档至 DRAFT（可选立即重新入库发布）。"""
        doc = self._get_doc_row(doc_id)
        if doc is None:
            raise ValueError(f"未找到知识库文档: {doc_id}")
        if doc["status"] != "RECYCLE_BIN":
            raise ValueError("仅回收站状态的文档可执行恢复操作")

        children = self._get_child_private_notes(doc_id)
        restore_ids = [doc_id, *[str(c["id"]) for c in children]]
        now_iso = now_cst_iso()
        ph = ",".join(f":r_{i}" for i in range(len(restore_ids)))
        params = {f"r_{i}": rid for i, rid in enumerate(restore_ids)}
        params["ts"] = now_iso

        with self.core_db.session() as session:
            session.execute(
                text(
                    f"""
                    UPDATE kb_documents
                    SET status = 'DRAFT',
                        pipeline_step = 3,
                        deleted_at = NULL,
                        purge_after_at = NULL,
                        updated_at = :ts
                    WHERE id IN ({ph})
                    """
                ),
                params,
            )

        if republish:
            return await self.publish_document(doc_id, change_summary="从回收站恢复并重新入库")
        return self.get_document_detail(doc_id)  # type: ignore[return-value]

    def hard_purge_document(
        self, doc_id: str, *, cascade_private_children: bool = False
    ) -> dict[str, Any]:
        """四端级联彻底硬清除（默认 cascade_private_children=False 先解绑保留子私密笔记，防止 ON DELETE CASCADE 留孤儿）。"""
        main_doc = self._get_doc_row(doc_id)
        if main_doc is None:
            raise ValueError(f"未找到知识库文档: {doc_id}")

        with self.core_db.session() as session:
            children = [
                dict(r)
                for r in session.execute(
                    text("SELECT * FROM kb_documents WHERE parent_doc_id = :pid ORDER BY created_at ASC"),
                    {"pid": doc_id},
                ).mappings().all()
            ]

        if not cascade_private_children and children:
            # 显式解绑全部子文档：彻底阻止 SQLite parent_doc_id ON DELETE CASCADE 误连坐删除导致孤儿向量
            now_iso = now_cst_iso()
            with self.core_db.session() as session:
                session.execute(
                    text(
                        """
                        UPDATE kb_documents
                        SET parent_doc_id = NULL,
                            doc_kind = CASE WHEN doc_kind = 'PRIVATE_NOTE' THEN 'DOC_ARCHIVE' ELSE doc_kind END,
                            updated_at = :ts
                        WHERE parent_doc_id = :pid
                        """
                    ),
                    {"pid": doc_id, "ts": now_iso},
                )
            for child in children:
                refreshed = self._get_doc_row(str(child["id"]))
                if refreshed and refreshed["status"] == "PUBLISHED" and bool(refreshed["sync_external_enabled"]):
                    self._run_export_adapters(refreshed, now_iso=now_iso, status="PUBLISHED")
            purge_targets = [main_doc]
        else:
            purge_targets = [*children, main_doc]

        purged_ids: list[str] = []
        affected_scopes: set[VisibilityScope] = set()
        candidate_raw_msg_ids: set[str] = set()

        for target in purge_targets:
            tid = str(target["id"])
            scope: VisibilityScope = target["visibility_scope"]
            affected_scopes.add(scope)
            purged_ids.append(tid)
            for mid in json.loads(target.get("source_raw_msg_ids_json") or "[]"):
                if mid:
                    candidate_raw_msg_ids.add(str(mid))

            # 四端清除 1：物理向量库 + FTS5
            self._remove_doc_vectors_and_fts(tid, scope)

            # 四端清除 2：外部适配器节点 + 本地 .md
            for adapter in self.export_registry.all_adapters():
                adapter.delete_document(tid, scope)

            # 四端清除 3：核心关系库彻底销毁（外键连带清理版本、同步映射与实体关系边）
            self.entity_graph.delete_document_relations(tid)
            with self.core_db.session() as session:
                session.execute(text("DELETE FROM kb_chunks_fts WHERE doc_id = :id"), {"id": tid})
                session.execute(text("DELETE FROM kb_chunks WHERE doc_id = :id"), {"id": tid})
                session.execute(
                    text("DELETE FROM external_sync_mappings WHERE doc_id = :id"), {"id": tid}
                )
                session.execute(text("DELETE FROM kb_doc_versions WHERE doc_id = :id"), {"id": tid})
                session.execute(text("DELETE FROM kb_documents WHERE id = :id"), {"id": tid})

        # 四端清除 4：按引用计数安全清理同作用域孤立 ./assets/ 与回拨无引用原始消息状态
        for sc in affected_scopes:
            self._cleanup_orphan_vault_assets(sc)
            self.registry_manager.refresh_chunk_count(sc)

        self._release_unreferenced_raw_messages(candidate_raw_msg_ids)

        return {
            "purged_doc_ids": purged_ids,
            "cascade_private_children": cascade_private_children,
            "unbound_private_children": [str(c["id"]) for c in children]
            if (not cascade_private_children and children)
            else [],
        }

    def _remove_doc_vectors_and_fts(self, doc_id: str, scope: VisibilityScope) -> None:
        with self.core_db.session() as session:
            cids = [
                int(r[0])
                for r in session.execute(
                    text("SELECT id FROM kb_chunks WHERE doc_id = :id"), {"id": doc_id}
                ).fetchall()
            ]
            session.execute(text("DELETE FROM kb_chunks_fts WHERE doc_id = :id"), {"id": doc_id})

        if cids:
            reg = self.registry_manager.get_active_registry(scope)
            if reg and self._store_for(scope).table_exists(str(reg["table_name"])):
                self._store_for(scope).delete_by_chunk_ids(str(reg["table_name"]), cids)

    def _cleanup_orphan_vault_assets(self, scope: VisibilityScope) -> int:
        """仅当同作用域下剩余文档及现存 .md 均不再引用时才清理孤立资产，绝不误删共用图片。"""
        sub = "public" if scope == "PUBLIC_GROUP" else "private"
        scope_dir = self.settings.markdown_vault_dir / sub
        assets_dir = scope_dir / "assets"
        if not assets_dir.exists():
            return 0

        referenced_rels: set[str] = set()
        with self.core_db.session() as session:
            doc_rows = session.execute(
                text(
                    "SELECT source_att_ids_json FROM kb_documents "
                    "WHERE visibility_scope = :scope "
                    "  AND status != 'RECYCLE_BIN' "
                    "  AND sync_external_enabled = 1"
                ),
                {"scope": scope},
            ).fetchall()
            att_ids: list[str] = []
            for r in doc_rows:
                att_ids.extend(json.loads(r[0] or "[]"))
            clean_aids = sorted({str(a) for a in att_ids if a})
            if clean_aids:
                ph = ",".join(f":a_{i}" for i in range(len(clean_aids)))
                params = {f"a_{i}": aid for i, aid in enumerate(clean_aids)}
                rel_rows = session.execute(
                    text(
                        f"SELECT local_rel_path FROM raw_attachments "
                        f"WHERE id IN ({ph}) AND local_rel_path IS NOT NULL"
                    ),
                    params,
                ).fetchall()
                for rr in rel_rows:
                    referenced_rels.add(str(rr[0]).replace("\\", "/"))

        candidates = [
            (fp, fp.relative_to(assets_dir).as_posix())
            for fp in assets_dir.rglob("*")
            if fp.is_file()
        ]
        unreferenced = [(fp, rel) for fp, rel in candidates if rel not in referenced_rels]
        if not unreferenced:
            return 0

        # 逐个流式扫描剩余 .md 文件，避免把全量 Markdown 拼进内存引发 OOM
        md_referenced: set[str] = set()
        for md_file in scope_dir.glob("*.md"):
            if not md_file.is_file():
                continue
            txt = md_file.read_text(encoding="utf-8", errors="ignore")
            for _fp, rel in unreferenced:
                if rel in txt:
                    md_referenced.add(rel)

        removed = 0
        for file_path, rel in unreferenced:
            if rel in md_referenced:
                continue
            file_path.unlink(missing_ok=True)
            removed += 1
        return removed

    def _release_unreferenced_raw_messages(self, candidate_ids: set[str]) -> None:
        if not candidate_ids:
            return
        with self.core_db.session() as session:
            all_docs = session.execute(
                text("SELECT source_raw_msg_ids_json FROM kb_documents")
            ).fetchall()
            still_referenced: set[str] = set()
            for r in all_docs:
                still_referenced.update(str(m) for m in json.loads(r[0] or "[]"))
            to_release = sorted(candidate_ids - still_referenced)
            if not to_release:
                return
            ph = ",".join(f":m_{i}" for i in range(len(to_release)))
            params = {f"m_{i}": mid for i, mid in enumerate(to_release)}
            params["ts"] = now_cst_iso()
            session.execute(
                text(
                    f"UPDATE raw_messages SET status = 'DEFERRED', updated_at = :ts "
                    f"WHERE id IN ({ph}) AND status = 'ARCHIVED_TO_KB'"
                ),
                params,
            )

    def build_migration_zip_file(
        self,
        target_scope: VisibilityScope,
        *,
        include_raw_evidence: bool = True,
    ) -> Path:
        """流式生成独立拆迁 ZIP 包（纯公开/纯私密绝对零交叉引用，防 2GB 容器 OOM）。"""
        tmp_root = self.settings.data_dir / ".tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        stamp = now_cst_iso().replace(":", "").replace("-", "")[:15]
        tag = "public_enterprise" if target_scope == "PUBLIC_GROUP" else "private_personal"
        zip_path = tmp_root / f"dafeiyu_migration_{tag}_{stamp}_{uuid.uuid4().hex[:6]}.zip"

        raw_root = self.settings.raw_attachments_dir.resolve()
        exported_doc_records: list[dict[str, Any]] = []
        referenced_raw_ids: set[str] = set()
        copied_assets: set[str] = set()

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            offset = 0
            page_size = 100
            while True:
                with self.core_db.session() as session:
                    docs = [
                        dict(r)
                        for r in session.execute(
                            text(
                                """
                                SELECT id, agent_id, profile_id, group_id, project_id, phase,
                                       visibility_scope, doc_kind, parent_doc_id, title, content_md,
                                       topic_name, tags_json, maturity_status, dynamic_metadata_json,
                                       proposer_qq_id, source_raw_msg_ids_json, source_att_ids_json,
                                       sync_external_enabled, pipeline_step, chunk_strategy_id,
                                       chunk_strategy_version, status, current_version,
                                       created_at, updated_at
                                FROM kb_documents
                                WHERE visibility_scope = :scope
                                  AND status IN ('PUBLISHED', 'DRAFT', 'DEPRECATED')
                                ORDER BY created_at ASC, id ASC
                                LIMIT :lim OFFSET :off
                                """
                            ),
                            {"scope": target_scope, "lim": page_size, "off": offset},
                        ).mappings().all()
                    ]
                if not docs:
                    break
                offset += len(docs)
                if target_scope == "PUBLIC_GROUP":
                    docs = [d for d in docs if d["doc_kind"] != "PRIVATE_NOTE"]

                for doc in docs:
                    doc_id = str(doc["id"])
                    att_ids: list[str] = json.loads(doc["source_att_ids_json"] or "[]")
                    raw_ids: list[str] = json.loads(doc["source_raw_msg_ids_json"] or "[]")
                    referenced_raw_ids.update(str(m) for m in raw_ids if m)

                    doc_atts: list[dict[str, str]] = []
                    if att_ids:
                        ph = ",".join(f":a_{i}" for i in range(len(att_ids)))
                        params = {f"a_{i}": aid for i, aid in enumerate(att_ids)}
                        with self.core_db.session() as session:
                            att_rows = session.execute(
                                text(
                                    f"""
                                    SELECT id, attachment_type, original_filename, local_rel_path
                                    FROM raw_attachments
                                    WHERE id IN ({ph}) AND local_rel_path IS NOT NULL
                                    """
                                ),
                                params,
                            ).mappings().all()
                        for ar in att_rows:
                            rel = str(ar["local_rel_path"] or "").strip().replace("\\", "/")
                            src = (raw_root / rel).resolve() if rel else None
                            if not rel or not src or raw_root not in src.parents or not src.is_file():
                                continue
                            arc_asset = f"assets/{rel}"
                            if arc_asset not in copied_assets:
                                zf.write(src, arcname=arc_asset)
                                copied_assets.add(arc_asset)
                            doc_atts.append(
                                {
                                    "att_id": str(ar["id"]),
                                    "type": str(ar["attachment_type"]),
                                    "filename": str(ar["original_filename"] or src.name),
                                    "rel_link": f"./{arc_asset}",
                                }
                            )

                    proposer_name = self._resolve_proposer_name(doc.get("proposer_qq_id"))
                    tags = json.loads(doc["tags_json"] or "[]")
                    dyn_meta = json.loads(doc["dynamic_metadata_json"] or "{}")

                    # 独立拆迁零交叉引用：私密包剥离 parent_doc_id，公开包绝无私密字段
                    payload = ExportDocumentPayload(
                        doc_id=doc_id,
                        visibility_scope=target_scope,
                        doc_kind=str(doc["doc_kind"]),
                        title=str(doc["title"]),
                        content_md=str(doc["content_md"]),
                        topic_name=str(doc["topic_name"]),
                        tags=tags,
                        maturity_status=str(doc["maturity_status"]),
                        proposer_name=proposer_name,
                        source_raw_msg_ids=raw_ids,
                        source_att_ids=att_ids,
                        dynamic_metadata=dyn_meta,
                        sync_external_enabled=True,
                        phase=str(doc["phase"]),
                        status=str(doc["status"]),
                        created_at=str(doc["created_at"]),
                        updated_at=str(doc["updated_at"]),
                        parent_doc_id=None,
                    )
                    md_text = render_markdown_document(payload, str(doc["content_md"]), doc_atts)
                    md_arcname = f"{doc_id}_{slugify_title(str(doc['title']))}.md"
                    zf.writestr(md_arcname, md_text.encode("utf-8"))

                    record = {
                        "id": doc_id,
                        "visibility_scope": target_scope,
                        "doc_kind": doc["doc_kind"],
                        "parent_doc_id": None,
                        "title": doc["title"],
                        "topic_name": doc["topic_name"],
                        "tags": tags,
                        "maturity_status": doc["maturity_status"],
                        "status": doc["status"],
                        "phase": doc["phase"],
                        "markdown_file": md_arcname,
                        "assets": [a["rel_link"] for a in doc_atts],
                        "source_raw_msg_ids": raw_ids,
                        "created_at": doc["created_at"],
                        "updated_at": doc["updated_at"],
                    }
                    if target_scope == "PRIVATE_OWNER":
                        record["proposer_qq_id"] = doc["proposer_qq_id"]
                    exported_doc_records.append(record)

            docs_jsonl = "\n".join(
                json.dumps(r, ensure_ascii=False) for r in exported_doc_records
            )
            zf.writestr("documents.jsonl", docs_jsonl.encode("utf-8"))

            raw_count = 0
            if include_raw_evidence and referenced_raw_ids:
                raw_list = sorted(referenced_raw_ids)
                ph = ",".join(f":rm_{i}" for i in range(len(raw_list)))
                params = {f"rm_{i}": mid for i, mid in enumerate(raw_list)}
                params["scope"] = target_scope
                with self.core_db.session() as session:
                    raw_rows = session.execute(
                        text(
                            f"""
                            SELECT id, source_type, visibility_scope, sender_card_snapshot,
                                   plain_text, unpacked_cards_json, msg_timestamp, created_at
                            FROM raw_messages
                            WHERE id IN ({ph}) AND visibility_scope = :scope
                            """
                        ),
                        params,
                    ).mappings().all()
                raw_count = len(raw_rows)
                raw_jsonl = "\n".join(
                    json.dumps(dict(rr), ensure_ascii=False) for rr in raw_rows
                )
                zf.writestr("raw_evidence.jsonl", raw_jsonl.encode("utf-8"))

            manifest = {
                "version": self.settings.app_version,
                "export_scope": target_scope,
                "zero_cross_reference": True,
                "doc_count": len(exported_doc_records),
                "asset_count": len(copied_assets),
                "raw_evidence_count": raw_count,
                "created_at": now_cst_iso(),
            }
            zf.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )

        return zip_path
