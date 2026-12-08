"""0-Token 待审收件箱时间聚簇、关注雷达读写、批量标记与原文穿透服务（严禁 import LLM/HTTP）。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy import text

from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_PROFILE_ID
from app.pipeline.text_utils import dir_size_bytes, now_cst_iso

_ALLOWED_RAW_STATUSES = frozenset(
    {"UNPROCESSED", "AI_SCREENED", "IN_CLEANING", "ARCHIVED_TO_KB", "IGNORED_NOISE", "DEFERRED"}
)


class InboxService:
    """严格 0-Token 的待审箱聚簇、关注雷达维护与演进统计聚合服务。"""

    def __init__(self, core_db: CoreDatabaseManager, settings: Settings) -> None:
        self.core_db = core_db
        self.settings = settings

    def list_time_clusters(
        self,
        *,
        visibility_scope: str | None = None,
        group_id: str | None = None,
        statuses: Sequence[str] = ("UNPROCESSED", "AI_SCREENED"),
        gap_minutes: int = 5,
        max_cluster_size: int = 30,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """按时间间隔对有效待审原始消息进行 0-Token 视觉聚簇并聚合原子附件。"""
        gap_sec = max(60, int(gap_minutes) * 60)
        cluster_cap = max(1, min(100, int(max_cluster_size)))
        valid_statuses = [s for s in statuses if s in _ALLOWED_RAW_STATUSES] or [
            "UNPROCESSED",
            "AI_SCREENED",
        ]

        conditions = [
            "m.is_system_command = 0",
            "m.is_local_noise = 0",
            "m.is_recalled = 0",
        ]
        params: dict[str, Any] = {}
        st_placeholders = ",".join(f":st_{i}" for i in range(len(valid_statuses)))
        for idx, st_val in enumerate(valid_statuses):
            params[f"st_{idx}"] = st_val
        conditions.append(f"m.status IN ({st_placeholders})")

        if visibility_scope:
            conditions.append("m.visibility_scope = :scope")
            params["scope"] = visibility_scope
        if group_id is not None and group_id != "":
            conditions.append("m.group_id = :gid")
            params["gid"] = group_id

        where_sql = " AND ".join(conditions)
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT m.id, m.source_type, m.visibility_scope, m.group_id, m.phase,
                           m.onebot_message_id, m.sender_qq_id, m.sender_card_snapshot,
                           mi.custom_alias, mi.latest_nickname,
                           m.reply_to_msg_id, m.forward_root_id,
                           m.raw_segments_json, m.unpacked_cards_json, m.plain_text,
                           m.msg_timestamp, m.status, m.screen_batch_id,
                           m.screen_suggestion_json, m.created_at
                    FROM raw_messages m
                    LEFT JOIN member_identities mi ON mi.qq_user_id = m.sender_qq_id
                    WHERE {where_sql}
                    ORDER BY m.msg_timestamp DESC, m.created_at DESC
                    LIMIT 2000
                    """
                ),
                params,
            ).mappings().all()

            msg_ids = [str(r["id"]) for r in rows]
            atts_by_msg = self._fetch_attachments_by_msg_ids(session, msg_ids)

        ordered_rows = sorted(
            rows,
            key=lambda r: (
                str(r["visibility_scope"]),
                str(r["group_id"]),
                int(r["msg_timestamp"]),
                str(r["created_at"]),
            ),
        )
        clusters: list[dict[str, Any]] = []
        current_msgs: list[dict[str, Any]] = []
        prev_key: tuple[str, str] | None = None
        prev_ts: int | None = None

        for row in ordered_rows:
            item = self._hydrate_raw_message(dict(row), atts_by_msg)
            key = (str(item["visibility_scope"]), str(item["group_id"]))
            ts = int(item["msg_timestamp"])

            should_split = (
                not current_msgs
                or key != prev_key
                or (prev_ts is not None and (ts - prev_ts) > gap_sec)
                or len(current_msgs) >= cluster_cap
            )
            if should_split and current_msgs:
                clusters.append(self._build_cluster_summary(current_msgs))
                current_msgs = []

            current_msgs.append(item)
            prev_key = key
            prev_ts = ts

        if current_msgs:
            clusters.append(self._build_cluster_summary(current_msgs))

        clusters.sort(key=lambda c: (c["end_ts"], c["start_ts"]), reverse=True)
        total_clusters = len(clusters)
        paged = clusters[offset : offset + limit]
        return {
            "clusters": paged,
            "total_clusters": total_clusters,
            "gap_minutes": gap_minutes,
        }

    @staticmethod
    def _fetch_attachments_by_msg_ids(
        session: Any, msg_ids: Sequence[str]
    ) -> dict[str, list[dict[str, Any]]]:
        if not msg_ids:
            return {}
        placeholders = ",".join(f":mid_{i}" for i in range(len(msg_ids)))
        params = {f"mid_{i}": mid for i, mid in enumerate(msg_ids)}
        att_rows = session.execute(
            text(
                f"""
                SELECT id, raw_message_id, visibility_scope, attachment_type,
                       original_filename, mime_type, file_size_bytes, local_rel_path,
                       normalized_url, sha256_hash, download_status, parse_status,
                       is_scanned_pdf, scanned_page_ratio, estimated_tokens,
                       estimated_cost_cny, extracted_text_md, parse_error, created_at
                FROM raw_attachments
                WHERE raw_message_id IN ({placeholders})
                ORDER BY created_at ASC
                """
            ),
            params,
        ).mappings().all()
        grouped: dict[str, list[dict[str, Any]]] = {}
        for att in att_rows:
            item = dict(att)
            item["is_scanned_pdf"] = bool(item["is_scanned_pdf"])
            grouped.setdefault(str(att["raw_message_id"]), []).append(item)
        return grouped

    @staticmethod
    def _hydrate_raw_message(
        row: dict[str, Any], atts_by_msg: dict[str, list[dict[str, Any]]]
    ) -> dict[str, Any]:
        alias = str(row.get("custom_alias") or "").strip()
        card = str(row.get("sender_card_snapshot") or "").strip()
        nick = str(row.get("latest_nickname") or "").strip()
        row["display_sender"] = alias or card or nick or "匿名成员"
        row["raw_segments"] = json.loads(row.pop("raw_segments_json") or "[]")
        row["unpacked_cards"] = json.loads(row.pop("unpacked_cards_json") or "[]")
        raw_sug = row.pop("screen_suggestion_json", None)
        row["screen_suggestion"] = json.loads(raw_sug) if raw_sug else None
        row["attachments"] = atts_by_msg.get(str(row["id"]), [])
        return row

    @staticmethod
    def _build_cluster_summary(messages: list[dict[str, Any]]) -> dict[str, Any]:
        all_atts = [att for msg in messages for att in msg["attachments"]]
        participants = list(dict.fromkeys(str(msg["display_sender"]) for msg in messages))
        return {
            "cluster_id": f"clu_{messages[0]['id']}",
            "visibility_scope": messages[0]["visibility_scope"],
            "group_id": messages[0]["group_id"],
            "phase": messages[0]["phase"],
            "start_ts": messages[0]["msg_timestamp"],
            "end_ts": messages[-1]["msg_timestamp"],
            "message_count": len(messages),
            "attachment_count": len(all_atts),
            "participants": participants,
            "raw_msg_ids": [m["id"] for m in messages],
            "messages": messages,
            "attachments": all_atts,
        }

    def get_attention_radar(self, profile_id: str = DEFAULT_PROFILE_ID) -> dict[str, Any]:
        """读取指定群配置的情报关注雷达规则。"""
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT id, group_name, active_phase, attention_radar_json "
                    "FROM group_profiles WHERE id = :pid"
                ),
                {"pid": profile_id},
            ).mappings().first()
        if row is None:
            raise ValueError(f"未找到群配置记录: {profile_id}")
        radar = json.loads(row["attention_radar_json"] or "{}")
        return {
            "profile_id": row["id"],
            "group_name": row["group_name"],
            "active_phase": row["active_phase"],
            "topics": list(radar.get("topics") or []),
            "keywords": list(radar.get("keywords") or []),
            "focus_directions": list(radar.get("focus_directions") or []),
            "exclude_terms": list(radar.get("exclude_terms") or []),
        }

    def update_attention_radar(
        self,
        profile_id: str = DEFAULT_PROFILE_ID,
        *,
        topics: list[str],
        keywords: list[str],
        focus_directions: list[str],
        exclude_terms: list[str],
    ) -> dict[str, Any]:
        """更新情报关注雷达规则，动态指引批处理初筛重点。"""
        payload = {
            "topics": [t.strip() for t in topics if t.strip()],
            "keywords": [k.strip() for k in keywords if k.strip()],
            "focus_directions": [d.strip() for d in focus_directions if d.strip()],
            "exclude_terms": [e.strip() for e in exclude_terms if e.strip()],
        }
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            res = session.execute(
                text(
                    "UPDATE group_profiles "
                    "SET attention_radar_json = :radar_json, updated_at = :now_iso "
                    "WHERE id = :pid"
                ),
                {
                    "radar_json": json.dumps(payload, ensure_ascii=False),
                    "now_iso": now_iso,
                    "pid": profile_id,
                },
            )
            if not res.rowcount:
                raise ValueError(f"未找到群配置记录: {profile_id}")
        return self.get_attention_radar(profile_id)

    def batch_mark_status(
        self, raw_msg_ids: Sequence[str], target_status: str
    ) -> dict[str, Any]:
        """批量变更原始消息状态（如忽略水话、暂存搁置或送入清洗）。"""
        if target_status not in _ALLOWED_RAW_STATUSES:
            raise ValueError(f"不支持的原始消息状态: {target_status}")
        cleaned_ids = [mid.strip() for mid in raw_msg_ids if mid and mid.strip()]
        if not cleaned_ids:
            return {"updated_count": 0, "target_status": target_status}

        placeholders = ",".join(f":id_{i}" for i in range(len(cleaned_ids)))
        params: dict[str, Any] = {"st": target_status, "now_iso": now_cst_iso()}
        for idx, mid in enumerate(cleaned_ids):
            params[f"id_{idx}"] = mid

        with self.core_db.session() as session:
            res = session.execute(
                text(
                    f"UPDATE raw_messages SET status = :st, updated_at = :now_iso "
                    f"WHERE id IN ({placeholders})"
                ),
                params,
            )
        return {"updated_count": int(res.rowcount or 0), "target_status": target_status}

    def get_raw_evidence(
        self, raw_msg_ids: Sequence[str], att_ids: Sequence[str] = ()
    ) -> dict[str, Any]:
        """原文一字未改穿透查询，完整还原消息混排与原始附件快照。"""
        clean_mids = [m.strip() for m in raw_msg_ids if m and m.strip()]
        clean_aids = [a.strip() for a in att_ids if a and a.strip()]
        messages: list[dict[str, Any]] = []
        extra_attachments: list[dict[str, Any]] = []

        with self.core_db.session() as session:
            if clean_mids:
                ph = ",".join(f":m_{i}" for i in range(len(clean_mids)))
                params = {f"m_{i}": mid for i, mid in enumerate(clean_mids)}
                rows = session.execute(
                    text(
                        f"""
                        SELECT m.*, mi.custom_alias, mi.latest_nickname
                        FROM raw_messages m
                        LEFT JOIN member_identities mi ON mi.qq_user_id = m.sender_qq_id
                        WHERE m.id IN ({ph})
                        ORDER BY m.msg_timestamp ASC
                        """
                    ),
                    params,
                ).mappings().all()
                atts_by_msg = self._fetch_attachments_by_msg_ids(session, clean_mids)
                messages = [self._hydrate_raw_message(dict(r), atts_by_msg) for r in rows]

            if clean_aids:
                ph = ",".join(f":a_{i}" for i in range(len(clean_aids)))
                params = {f"a_{i}": aid for i, aid in enumerate(clean_aids)}
                att_rows = session.execute(
                    text(
                        f"""
                        SELECT id, raw_message_id, visibility_scope, attachment_type,
                               original_filename, mime_type, file_size_bytes, local_rel_path,
                               normalized_url, sha256_hash, download_status, parse_status,
                               is_scanned_pdf, scanned_page_ratio, extracted_text_md, created_at
                        FROM raw_attachments
                        WHERE id IN ({ph})
                        """
                    ),
                    params,
                ).mappings().all()
                extra_attachments = [dict(r) for r in att_rows]

        return {"messages": messages, "attachments": extra_attachments}

    def get_evolution_stats(self) -> dict[str, Any]:
        """为 Phase 4 数据库演进仪表盘提供 0-Token 全口径统计快照。"""
        with self.core_db.session() as session:
            raw_rows = session.execute(
                text("SELECT status, COUNT(*) AS cnt FROM raw_messages GROUP BY status")
            ).mappings().all()
            doc_rows = session.execute(
                text(
                    """
                    SELECT visibility_scope, status, doc_kind, COUNT(*) AS cnt
                    FROM kb_documents
                    GROUP BY visibility_scope, status, doc_kind
                    """
                )
            ).mappings().all()
            chunk_rows = session.execute(
                text(
                    """
                    SELECT visibility_scope, chunk_strategy_version, COUNT(*) AS cnt
                    FROM kb_chunks
                    WHERE is_active = 1
                    GROUP BY visibility_scope, chunk_strategy_version
                    """
                )
            ).mappings().all()
            vec_rows = session.execute(
                text(
                    """
                    SELECT id, visibility_scope, embed_model_id, embed_dim,
                           index_generation, table_name, status, chunk_count
                    FROM vector_index_registry
                    WHERE status = 'ACTIVE'
                    ORDER BY visibility_scope ASC
                    """
                )
            ).mappings().all()
            sync_rows = session.execute(
                text(
                    """
                    SELECT adapter_name, sync_status, COUNT(*) AS cnt
                    FROM external_sync_mappings
                    GROUP BY adapter_name, sync_status
                    """
                )
            ).mappings().all()

        return {
            "raw_messages_by_status": {str(r["status"]): int(r["cnt"]) for r in raw_rows},
            "kb_documents_breakdown": [dict(r) for r in doc_rows],
            "active_chunks_by_strategy": [dict(r) for r in chunk_rows],
            "active_vector_indices": [dict(r) for r in vec_rows],
            "external_sync_breakdown": [dict(r) for r in sync_rows],
            "disk_usage_bytes": {
                "db_dir": dir_size_bytes(self.settings.db_dir),
                "raw_attachments_dir": dir_size_bytes(self.settings.raw_attachments_dir),
                "markdown_vault_dir": dir_size_bytes(self.settings.markdown_vault_dir),
                "backups_dir": dir_size_bytes(self.settings.backups_dir),
            },
        }
