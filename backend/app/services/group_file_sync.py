"""Phase 14 文件管理群 QQ「群文件」三态增量对账与 DEPRECATED/回收站联动服务（严格 0-Token）。"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotAPIError, OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.memory.isolation import KnowledgeIsolationService
from app.pipeline.text_utils import now_cst_iso
from app.services.account_shield import GLOBAL_OWNER_PROFILE_ID


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _safe_json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, list) else []
    except ValueError:
        return []


class GroupFileSyncService:
    """0-Token QQ 群文件三态增量对账（ADDED / UPDATED / EXTERNALLY_DELETED）与死档清理闭环。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        onebot: OneBotV11Adapter | None = None,
        isolation: KnowledgeIsolationService | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.onebot = onebot
        self.isolation = isolation

    def _resolve_group_profile(self, session: Any, group_id: str) -> tuple[str, str, str, str, dict[str, Any]]:
        row = session.execute(
            text(
                "SELECT id, agent_id, active_phase, project_id, dynamic_schema_json "
                "FROM group_profiles "
                "WHERE qq_group_id = :gid AND id != :global_pid LIMIT 1"
            ),
            {"gid": group_id, "global_pid": GLOBAL_OWNER_PROFILE_ID},
        ).mappings().first()
        if row is None:
            row = session.execute(
                text(
                    "SELECT id, agent_id, active_phase, project_id, dynamic_schema_json "
                    "FROM group_profiles WHERE id = :pid LIMIT 1"
                ),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()
        if row is None:
            return DEFAULT_PROFILE_ID, DEFAULT_AGENT_ID, "INCUBATION", "proj_default", {}
        return (
            str(row["id"]),
            str(row["agent_id"]),
            str(row["active_phase"] or "INCUBATION"),
            str(row["project_id"] or "proj_default"),
            _safe_json_dict(row["dynamic_schema_json"]),
        )

    def _find_linked_docs_by_att_ids(
        self, session: Any, group_id: str, att_ids: set[str]
    ) -> list[dict[str, Any]]:
        if not att_ids:
            return []
        rows = session.execute(
            text(
                "SELECT id, title, status, group_id, source_att_ids_json, updated_at "
                "FROM kb_documents "
                "WHERE visibility_scope = 'PUBLIC_GROUP' "
                "  AND status IN ('PUBLISHED', 'DRAFT') "
                "  AND (group_id = :gid OR COALESCE(group_id, '') = '')"
            ),
            {"gid": group_id},
        ).mappings().all()
        matched: list[dict[str, Any]] = []
        for r in rows:
            src_atts = {str(x) for x in _safe_json_list(r["source_att_ids_json"])}
            if src_atts & att_ids:
                matched.append(
                    {
                        "doc_id": str(r["id"]),
                        "title": str(r["title"]),
                        "status": str(r["status"]),
                        "updated_at": str(r["updated_at"]),
                    }
                )
        return matched

    async def reconcile_group_files(self, group_id: str) -> dict[str, Any]:
        """0-Token 扫描 QQ 群文件并与本地 raw_attachments/kb_documents 进行三态增量对账。"""
        gid = str(group_id or "").strip() or self.settings.target_group_id.strip()
        if not self.onebot or not getattr(self.onebot, "connected", False) or not gid:
            raise OneBotAPIError("OneBot 未连接或未指定有效的目标 QQ 群号")

        root_data = await self.onebot.get_group_root_files(gid)
        collected: list[dict[str, Any]] = []
        folder_queue: list[tuple[str, str]] = []
        visited_folders: set[str] = set()
        folder_names: dict[str, str] = {"": "根目录"}

        def _collect(payload: dict[str, Any], folder_id: str = "") -> None:
            for folder in payload.get("folders", []) or []:
                if isinstance(folder, dict) and folder.get("folder_id"):
                    fid = str(folder["folder_id"])
                    fname = str(folder.get("folder_name") or fid)
                    folder_names[fid] = fname
                    if fid not in visited_folders:
                        folder_queue.append((fid, fname))
            for f in payload.get("files", []) or []:
                if isinstance(f, dict):
                    item = dict(f)
                    item["_folder_id"] = folder_id
                    item["_folder_name"] = folder_names.get(folder_id, folder_id or "根目录")
                    collected.append(item)

        _collect(root_data, "")
        max_folders = 30
        while folder_queue and len(visited_folders) < max_folders:
            fid, _fname = folder_queue.pop(0)
            visited_folders.add(fid)
            sub_data = await self.onebot.get_group_files_by_folder(gid, fid)
            _collect(sub_data, fid)

        now_iso = now_cst_iso()
        live_by_norm: dict[str, dict[str, Any]] = {}
        for f in collected:
            file_id = str(f.get("file_id") or "").strip()
            fname = str(f.get("file_name") or f.get("name") or "unknown_file").strip()
            fsize = int(f.get("file_size") or f.get("size") or 0)
            norm_key = (
                f"qqgroupfile://{gid}/{file_id}"
                if file_id
                else f"qqgroupfile://{gid}/{fname}:{fsize}"
            )
            live_by_norm[norm_key] = {
                "norm_key": norm_key,
                "file_id": file_id,
                "file_name": fname,
                "file_size_bytes": fsize,
                "busid": int(f.get("busid") or 102),
                "folder_id": str(f.get("_folder_id") or ""),
                "folder_name": str(f.get("_folder_name") or "根目录"),
                "uploader_qq_id": str(f.get("uploader") or f.get("user_id") or ""),
                "upload_time": int(f.get("upload_time") or f.get("modify_time") or 0),
            }

        added_items: list[dict[str, Any]] = []
        updated_items: list[dict[str, Any]] = []
        ext_deleted_items: list[dict[str, Any]] = []
        synced_count = 0

        with self.core_db.profile_lock, self.core_db.session() as session:
            profile_id, agent_id, active_phase, project_id, dyn = self._resolve_group_profile(
                session, gid
            )
            prev_state = dyn.get("_group_file_sync_state")
            state_entries: dict[str, dict[str, Any]] = (
                dict(prev_state.get("entries") or {}) if isinstance(prev_state, dict) else {}
            )

            existing_rows = session.execute(
                text(
                    "SELECT id, normalized_url, original_filename, file_size_bytes, "
                    "download_status, parse_status, created_at "
                    "FROM raw_attachments "
                    "WHERE group_id = :gid AND normalized_url LIKE :pfx"
                ),
                {"gid": gid, "pfx": f"qqgroupfile://{gid}/%"},
            ).mappings().all()
            existing_by_norm = {str(r["normalized_url"]): dict(r) for r in existing_rows}

            # 识别同名但已更换 file_id 的潜在旧版本候选
            missing_old_by_name: dict[str, list[dict[str, Any]]] = {}
            for norm_k, erow in existing_by_norm.items():
                if norm_k not in live_by_norm:
                    old_entry = state_entries.get(norm_k) or {}
                    if old_entry.get("sync_state") == "ARCHIVED_DEPRECATED":
                        continue
                    fname_key = str(erow["original_filename"]).strip().lower()
                    missing_old_by_name.setdefault(fname_key, []).append(erow)

            superseded_old_norms: set[str] = set()
            for norm_k, meta in live_by_norm.items():
                if norm_k in existing_by_norm:
                    synced_count += 1
                    erow = existing_by_norm[norm_k]
                    prev_entry = state_entries.get(norm_k) or {}
                    state_entries[norm_k] = {
                        **prev_entry,
                        **meta,
                        "att_id": str(erow["id"]),
                        "sync_state": prev_entry.get("sync_state")
                        if prev_entry.get("sync_state") in {"ADDED", "UPDATED"}
                        and erow["parse_status"] == "UNPARSED"
                        else "SYNCED",
                        "last_seen_at": now_iso,
                    }
                    continue

                # 新增或同名新版更新：绝不自动下载，超 50MB 标记 SKIPPED_TOO_LARGE
                dl_status = (
                    "SKIPPED_TOO_LARGE"
                    if meta["file_size_bytes"] > self.settings.max_attachment_bytes
                    else "METADATA_ONLY"
                )
                att_id = f"att_{uuid.uuid4().hex[:16]}"
                session.execute(
                    text(
                        """
                        INSERT INTO raw_attachments (
                            id, raw_message_id, agent_id, profile_id, group_id,
                            project_id, phase, visibility_scope, attachment_type,
                            normalized_url, original_filename, file_size_bytes,
                            download_status, parse_status, created_at, updated_at
                        ) VALUES (
                            :id, NULL, :aid, :pid, :gid,
                            :proj, :phase, 'PUBLIC_GROUP', 'DOCUMENT',
                            :norm_key, :fname, :fsize,
                            :dl_status, 'UNPARSED', :ts, :ts
                        )
                        """
                    ),
                    {
                        "id": att_id,
                        "aid": agent_id,
                        "pid": profile_id,
                        "gid": gid,
                        "proj": project_id,
                        "phase": active_phase,
                        "norm_key": norm_k,
                        "fname": meta["file_name"],
                        "fsize": meta["file_size_bytes"],
                        "dl_status": dl_status,
                        "ts": now_iso,
                    },
                )

                fname_key = meta["file_name"].strip().lower()
                old_candidates = missing_old_by_name.get(fname_key) or []
                if old_candidates:
                    old_row = old_candidates[0]
                    old_norm = str(old_row["normalized_url"])
                    superseded_old_norms.add(old_norm)
                    linked_old_docs = self._find_linked_docs_by_att_ids(
                        session, gid, {str(old_row["id"])}
                    )
                    entry = {
                        **meta,
                        "att_id": att_id,
                        "sync_state": "UPDATED",
                        "previous_att_id": str(old_row["id"]),
                        "previous_norm_key": old_norm,
                        "previous_file_size_bytes": int(old_row["file_size_bytes"] or 0),
                        "linked_old_docs": linked_old_docs,
                        "detected_at": now_iso,
                        "last_seen_at": now_iso,
                    }
                    state_entries[norm_k] = entry
                    if old_norm in state_entries:
                        state_entries[old_norm]["sync_state"] = "SUPERSEDED_OLD"
                    updated_items.append(entry)
                else:
                    entry = {
                        **meta,
                        "att_id": att_id,
                        "sync_state": "ADDED",
                        "detected_at": now_iso,
                        "last_seen_at": now_iso,
                    }
                    state_entries[norm_k] = entry
                    added_items.append(entry)

            # 第 3 态：QQ 端已被外部删除的存量群文件（后台标黄待主人确认转 DEPRECATED）
            for norm_k, erow in existing_by_norm.items():
                if norm_k in live_by_norm or norm_k in superseded_old_norms:
                    continue
                prev_entry = state_entries.get(norm_k) or {}
                if prev_entry.get("sync_state") == "ARCHIVED_DEPRECATED":
                    continue
                linked_docs = self._find_linked_docs_by_att_ids(session, gid, {str(erow["id"])})
                del_entry = {
                    **prev_entry,
                    "norm_key": norm_k,
                    "att_id": str(erow["id"]),
                    "file_name": str(erow["original_filename"]),
                    "file_size_bytes": int(erow["file_size_bytes"] or 0),
                    "sync_state": "EXTERNALLY_DELETED",
                    "linked_docs": linked_docs,
                    "needs_deprecate_confirm": len(linked_docs) > 0,
                    "detected_at": prev_entry.get("detected_at") or now_iso,
                }
                state_entries[norm_k] = del_entry
                ext_deleted_items.append(del_entry)

            dyn["_group_file_sync_state"] = {
                "last_reconciled_at": now_iso,
                "folders_visited": len(visited_folders),
                "live_count": len(live_by_norm),
                "entries": state_entries,
            }
            session.execute(
                text(
                    "UPDATE group_profiles SET dynamic_schema_json = :dyn, updated_at = :ts "
                    "WHERE id = :pid"
                ),
                {"dyn": json.dumps(dyn, ensure_ascii=False), "ts": now_iso, "pid": profile_id},
            )

        return {
            "group_id": gid,
            "reconciled_at": now_iso,
            "folders_visited": len(visited_folders),
            "scanned_total": len(live_by_norm),
            "added_count": len(added_items),
            "updated_count": len(updated_items),
            "externally_deleted_count": len(ext_deleted_items),
            "synced_count": synced_count,
            "added": added_items,
            "updated": updated_items,
            "externally_deleted": ext_deleted_items,
        }

    def get_reconciliation_view(self, group_id: str) -> dict[str, Any]:
        """0-Token 读取指定文件管理群最新三态对账台账。"""
        gid = str(group_id or "").strip() or self.settings.target_group_id.strip()
        with self.core_db.session() as session:
            _pid, _aid, _ph, _proj, dyn = self._resolve_group_profile(session, gid)
            sync_state = dyn.get("_group_file_sync_state")
            entries = (
                dict(sync_state.get("entries") or {})
                if isinstance(sync_state, dict)
                else {}
            )
            added: list[dict[str, Any]] = []
            updated: list[dict[str, Any]] = []
            ext_deleted: list[dict[str, Any]] = []
            synced: list[dict[str, Any]] = []

            for item in entries.values():
                if not isinstance(item, dict):
                    continue
                st = str(item.get("sync_state") or "SYNCED")
                if st == "ADDED":
                    added.append(item)
                elif st == "UPDATED":
                    updated.append(item)
                elif st == "EXTERNALLY_DELETED":
                    # 实时刷新关联未废弃文档列表
                    att_id = str(item.get("att_id") or "")
                    linked = (
                        self._find_linked_docs_by_att_ids(session, gid, {att_id})
                        if att_id
                        else []
                    )
                    ext_deleted.append(
                        {
                            **item,
                            "linked_docs": linked,
                            "needs_deprecate_confirm": len(linked) > 0,
                        }
                    )
                elif st == "SYNCED":
                    synced.append(item)

        return {
            "group_id": gid,
            "last_reconciled_at": (sync_state or {}).get("last_reconciled_at")
            if isinstance(sync_state, dict)
            else None,
            "added": added,
            "updated": updated,
            "externally_deleted": ext_deleted,
            "synced": synced,
            "counts": {
                "added": len(added),
                "updated": len(updated),
                "externally_deleted": len(ext_deleted),
                "synced": len(synced),
            },
        }

    def confirm_external_deletion_deprecate(
        self,
        *,
        group_id: str,
        att_id: str,
        doc_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """主人一键确认将 QQ 端已外部删除群文件对应的知识文档转为 DEPRECATED（保留历史溯源）。"""
        if self.isolation is None:
            raise RuntimeError("KnowledgeIsolationService 未装配")
        gid = str(group_id or "").strip()
        target_att_id = str(att_id or "").strip()
        if not target_att_id:
            raise ValueError("att_id 不能为空")

        with self.core_db.session() as session:
            linked = self._find_linked_docs_by_att_ids(session, gid, {target_att_id})
        target_doc_ids = [
            str(d).strip()
            for d in (doc_ids if doc_ids else [x["doc_id"] for x in linked])
            if str(d).strip()
        ]

        deprecated_docs: list[str] = []
        for did in target_doc_ids:
            self.isolation.deprecate_document(
                did,
                reason="QQ 群文件已被外部删除，主人确认置为 DEPRECATED 退出公开检索",
            )
            deprecated_docs.append(did)

        now_iso = now_cst_iso()
        with self.core_db.profile_lock, self.core_db.session() as session:
            profile_id, _aid, _ph, _proj, dyn = self._resolve_group_profile(session, gid)
            sync_state = dyn.get("_group_file_sync_state")
            if isinstance(sync_state, dict) and isinstance(sync_state.get("entries"), dict):
                for entry in sync_state["entries"].values():
                    if isinstance(entry, dict) and str(entry.get("att_id")) == target_att_id:
                        entry["sync_state"] = "ARCHIVED_DEPRECATED"
                        entry["deprecated_doc_ids"] = deprecated_docs
                        entry["confirmed_at"] = now_iso
                session.execute(
                    text(
                        "UPDATE group_profiles SET dynamic_schema_json = :dyn, updated_at = :ts "
                        "WHERE id = :pid"
                    ),
                    {"dyn": json.dumps(dyn, ensure_ascii=False), "ts": now_iso, "pid": profile_id},
                )

        return {
            "group_id": gid,
            "att_id": target_att_id,
            "deprecated_doc_ids": deprecated_docs,
            "deprecated_count": len(deprecated_docs),
        }

    def confirm_version_supersede(
        self,
        *,
        group_id: str,
        old_doc_id: str,
        new_doc_id: str | None = None,
    ) -> dict[str, Any]:
        """确认文件群同名新版取代旧版：将旧文档置为 DEPRECATED 并关联新文档 ID。"""
        if self.isolation is None:
            raise RuntimeError("KnowledgeIsolationService 未装配")
        self.isolation.deprecate_document(
            old_doc_id.strip(),
            reason=f"群 {group_id} 群文件已更新至新版文档",
            superseded_by_doc_id=new_doc_id.strip() if new_doc_id else None,
        )
        return {
            "group_id": group_id,
            "old_doc_id": old_doc_id.strip(),
            "superseded_by_doc_id": new_doc_id.strip() if new_doc_id else None,
            "status": "DEPRECATED",
        }
