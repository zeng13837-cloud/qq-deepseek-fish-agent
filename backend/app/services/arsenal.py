"""Phase 11 GitHub 开源项目推荐 MD 零遗漏引擎与兵器库全渠道管理服务。

遵守 V2.0 代码铁律：
- 零 DDL 变动：复用 kb_documents (doc_kind='DOC_ARCHIVE'/'PRIVATE_NOTE', dynamic_metadata_json.sub_kind='GITHUB_REPO')
  及 async_jobs (job_type='PARSE_ATTACHMENT')；
- 增量合并绝不覆盖既有 PRIVATE_NOTE 私密批注；
- 计数拆解严格走 0-Token 本地 github_md_parser.py，AI 补齐仅在批次执行时按需调用 FinOpsGateway。
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.vectors import VisibilityScope
from app.gateway.finops_breaker import (
    BudgetTrippedError,
    FinOpsGateway,
    ProviderUnavailableError,
)
from app.memory.isolation import KnowledgeIsolationService
from app.pipeline.github_md_parser import canonicalize_repo_url, parse_github_markdown
from app.pipeline.text_utils import now_cst_iso

_FOLLOW_STATUS_ALLOWED = frozenset({"#待调研", "#已试用", "#备选方案", "#已淘汰"})
_VALUE_RATING_ALLOWED = frozenset({"HIGH", "MEDIUM", "LOW"})
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_json_array(raw_reply: str) -> list[dict[str, Any]]:
    cleaned = raw_reply.strip()
    m = _FENCE_RE.search(cleaned)
    if m:
        cleaned = m.group(1).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    if isinstance(parsed, dict):
        items = parsed.get("items") or parsed.get("repos") or [parsed]
        return [x for x in items if isinstance(x, dict)]
    return []


def _format_repo_markdown(item: dict[str, Any], extra_sources: list[dict[str, Any]]) -> str:
    lines = [
        f"# {item['repo_name']}",
        "",
        f"- **仓库链接**：{item['repo_url'] or '待补充（无标准仓库链接）'}",
        f"- **核心用途**：{item['core_purpose'] or '待完善'}",
        f"- **适用场景**：{'、'.join(item.get('use_cases') or ['通用参考'])}",
        f"- **技术栈标签**：{'、'.join(item.get('tech_stack') or ['待补充'])}",
        f"- **实用价值评级**：{item.get('value_rating') or 'MEDIUM'}",
        f"- **跟进状态**：{item.get('follow_status') or '#待调研'}",
    ]
    if item.get("warning"):
        lines.append(f"- **核对提醒**：{item['warning']}")
    if extra_sources:
        lines.extend(["", "## 推荐来源记录"])
        for src in extra_sources[-10:]:
            label = src.get("channel") or src.get("source_type") or "导入"
            snippet = str(src.get("snippet") or "").strip()
            ts = str(src.get("imported_at") or "")
            lines.append(f"- [{label}] {ts} {snippet[:160]}".strip())
    return "\n".join(lines).strip()


class ArsenalService:
    """GitHub 开源项目兵器库：0-Token 双层计数、分批断点续传、重复增量合并与双轨入库。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        isolation: KnowledgeIsolationService,
        finops: FinOpsGateway | None = None,
    ) -> None:
        self.core_db = core_db
        self.isolation = isolation
        self.finops = finops

    def preview_markdown(self, md_text: str) -> dict[str, Any]:
        """0-Token 双层交叉计数预检，返回 M/N 计数、待补链条目与红绿灯状态。"""
        return parse_github_markdown(md_text)

    def create_import_job(
        self,
        *,
        md_text: str,
        default_visibility_scope: VisibilityScope = "PRIVATE_OWNER",
        source_channel: str = "WEB_UPLOAD",
        source_raw_msg_id: str | None = None,
        source_att_id: str | None = None,
        batch_size: int = 5,
        use_llm: bool = False,
        fallback_zero_token_on_error: bool = False,
    ) -> dict[str, Any]:
        """创建 GitHub MD 分批建档任务（复用 async_jobs.PARSE_ATTACHMENT，0-Token 预拆解落盘）。"""
        if default_visibility_scope not in ("PUBLIC_GROUP", "PRIVATE_OWNER"):
            raise ValueError(f"非法密级: {default_visibility_scope}")
        parsed = parse_github_markdown(md_text)
        if parsed["expected_count"] == 0:
            raise ValueError("未在 Markdown 中识别到任何开源项目条目或仓库链接")

        job_id = f"ars_{uuid.uuid4().hex[:14]}"
        now_iso = now_cst_iso()
        job_items: list[dict[str, Any]] = []
        for raw_item in parsed["items"]:
            job_items.append(
                {
                    **raw_item,
                    "status": "PENDING",
                    "visibility_scope": None,  # None 表示跟随 default_visibility_scope
                    "private_note_md": "",
                    "doc_id": None,
                    "action_taken": None,
                    "error": None,
                }
            )

        payload = {
            "sub_job": "GITHUB_MD_IMPORT",
            "source_hash": parsed["source_hash"],
            "source_channel": source_channel,
            "source_raw_msg_id": source_raw_msg_id,
            "source_att_id": source_att_id,
            "default_visibility_scope": default_visibility_scope,
            "batch_size": max(1, min(20, int(batch_size))),
            "use_llm": bool(use_llm),
            "fallback_zero_token_on_error": bool(fallback_zero_token_on_error),
            "structural_count": parsed["structural_count"],
            "url_count": parsed["url_count"],
            "expected_count": parsed["expected_count"],
            "missing_url_count": parsed["missing_url_count"],
            "cursor": 0,
            "created_count": 0,
            "merged_count": 0,
            "items": job_items,
        }

        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO async_jobs (
                        id, job_type, payload_json, status, progress_pct,
                        attempts, max_attempts, created_at, updated_at
                    ) VALUES (
                        :id, 'PARSE_ATTACHMENT', :payload, 'QUEUED', 0,
                        0, 3, :now_iso, :now_iso
                    )
                    """
                ),
                {
                    "id": job_id,
                    "payload": json.dumps(payload, ensure_ascii=False),
                    "now_iso": now_iso,
                },
            )
        return self.get_import_job(job_id)

    def create_import_job_from_attachment(
        self,
        att_id: str,
        *,
        default_visibility_scope: VisibilityScope | None = None,
        batch_size: int = 5,
        use_llm: bool = False,
        fallback_zero_token_on_error: bool = False,
    ) -> dict[str, Any]:
        """从已入库 Markdown 附件（Web 上传或 QQ 群/私聊 .md）一键拉起零遗漏建档任务。"""
        with self.core_db.session() as session:
            att = session.execute(
                text("SELECT * FROM raw_attachments WHERE id = :id"),
                {"id": att_id},
            ).mappings().first()
        if att is None:
            raise ValueError(f"未找到原始附件: {att_id}")

        md_text = str(att.get("extracted_text_md") or "").strip()
        if not md_text:
            rel = str(att.get("local_rel_path") or "").strip()
            if rel:
                base_dir = self.isolation.settings.raw_attachments_dir.resolve()
                target = (base_dir / rel).resolve()
                if base_dir in target.parents and target.is_file():
                    raw_bytes = target.read_bytes()
                    try:
                        md_text = raw_bytes.decode("utf-8")
                    except UnicodeDecodeError:
                        md_text = raw_bytes.decode("gb18030", errors="replace")
        if not md_text.strip():
            raise ValueError("该附件尚无可读 Markdown 内容，请先确保本地文件已落盘或手工粘贴")

        scope: VisibilityScope = default_visibility_scope or (
            "PUBLIC_GROUP" if att["visibility_scope"] == "PUBLIC_GROUP" else "PRIVATE_OWNER"
        )
        return self.create_import_job(
            md_text=md_text,
            default_visibility_scope=scope,
            source_channel="ATTACHMENT_MD",
            source_raw_msg_id=att.get("raw_message_id"),
            source_att_id=att_id,
            batch_size=batch_size,
            use_llm=use_llm,
            fallback_zero_token_on_error=fallback_zero_token_on_error,
        )

    def _load_job_row(self, job_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM async_jobs WHERE id = :id"),
                {"id": job_id},
            ).mappings().first()
        if row is None:
            raise ValueError(f"未找到开源清单导入任务: {job_id}")
        payload = json.loads(row["payload_json"] or "{}")
        if payload.get("sub_job") != "GITHUB_MD_IMPORT":
            raise ValueError(f"任务 {job_id} 不是 GitHub 开源 MD 导入任务")
        return dict(row), payload

    def _save_job_state(
        self,
        job_id: str,
        payload: dict[str, Any],
        *,
        status: str,
        error_message: str | None = None,
        bump_attempts: bool = False,
    ) -> None:
        items = payload["items"]
        done_cnt = sum(1 for it in items if it.get("status") == "DONE")
        total = max(1, len(items))
        pct = round(done_cnt * 100 / total)
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    UPDATE async_jobs
                    SET payload_json = :payload,
                        status = :st,
                        progress_pct = :pct,
                        attempts = attempts + :inc,
                        error_message = :err,
                        updated_at = :ts
                    WHERE id = :id
                    """
                ),
                {
                    "payload": json.dumps(payload, ensure_ascii=False),
                    "st": status,
                    "pct": pct,
                    "inc": 1 if bump_attempts else 0,
                    "err": error_message,
                    "ts": now_iso,
                    "id": job_id,
                },
            )

    @staticmethod
    def _build_verification_summary(row: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        items = payload.get("items") or []
        expected = int(payload.get("expected_count") or len(items))
        done_cnt = sum(1 for it in items if it.get("status") == "DONE")
        failed_cnt = sum(1 for it in items if it.get("status") == "FAILED")
        pending_cnt = sum(1 for it in items if it.get("status") == "PENDING")
        missing_url_cnt = sum(1 for it in items if it.get("needs_url_attention"))

        if row["status"] == "SUCCEEDED" and done_cnt == expected:
            light = "AMBER" if missing_url_cnt > 0 else "GREEN"
        elif failed_cnt > 0 or row["status"] == "FAILED":
            light = "RED"
        elif missing_url_cnt > 0:
            light = "AMBER"
        else:
            light = "GREEN" if done_cnt == expected else "AMBER"

        return {
            "job_id": row["id"],
            "status": row["status"],
            "progress_pct": int(row["progress_pct"]),
            "default_visibility_scope": payload.get("default_visibility_scope", "PRIVATE_OWNER"),
            "structural_count": int(payload.get("structural_count") or 0),
            "url_count": int(payload.get("url_count") or 0),
            "expected_count": expected,
            "extracted_count": done_cnt,
            "pending_count": pending_cnt,
            "failed_count": failed_cnt,
            "missing_count": max(0, expected - done_cnt),
            "missing_url_count": missing_url_cnt,
            "created_count": int(payload.get("created_count") or 0),
            "merged_count": int(payload.get("merged_count") or 0),
            "traffic_light": light,
            "coverage_label": f"已提取 {done_cnt} / {expected} 项，遗漏 {max(0, expected - done_cnt)} 项",
            "error_message": row.get("error_message"),
            "items": items,
        }

    def get_import_job(self, job_id: str) -> dict[str, Any]:
        """读取任务详情与红绿灯覆盖率核对摘要。"""
        row, payload = self._load_job_row(job_id)
        return self._build_verification_summary(row, payload)

    def update_job_options(
        self,
        job_id: str,
        *,
        default_visibility_scope: VisibilityScope | None = None,
        use_llm: bool | None = None,
        item_overrides: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """在核对页切换默认公开/私密开关，或对单条补链、调密级、填私密批注。"""
        row, payload = self._load_job_row(job_id)
        if default_visibility_scope is not None:
            if default_visibility_scope not in ("PUBLIC_GROUP", "PRIVATE_OWNER"):
                raise ValueError(f"非法密级: {default_visibility_scope}")
            payload["default_visibility_scope"] = default_visibility_scope
        if use_llm is not None:
            payload["use_llm"] = bool(use_llm)

        if item_overrides:
            by_idx = {int(it["index"]): it for it in payload["items"]}
            for ov in item_overrides:
                idx = int(ov.get("index", -1))
                target = by_idx.get(idx)
                if target is None:
                    continue
                if "visibility_scope" in ov and ov["visibility_scope"] in (
                    None,
                    "PUBLIC_GROUP",
                    "PRIVATE_OWNER",
                ):
                    target["visibility_scope"] = ov["visibility_scope"]
                if "private_note_md" in ov and ov["private_note_md"] is not None:
                    target["private_note_md"] = str(ov["private_note_md"])
                if ov.get("repo_url"):
                    std_u, canon_k, is_repo = canonicalize_repo_url(str(ov["repo_url"]))
                    if std_u:
                        target["repo_url"] = std_u
                        target["canonical_repo_key"] = canon_k
                        target["has_repo_url"] = True
                        target["needs_url_attention"] = not is_repo
                        target["warning"] = (
                            ""
                            if is_repo
                            else "仅检测到非标准仓库外链（非 GitHub/Gitee/HF），请核对是否补齐仓库地址"
                        )
                if ov.get("follow_status") in _FOLLOW_STATUS_ALLOWED:
                    target["follow_status"] = ov["follow_status"]
                if ov.get("value_rating") in _VALUE_RATING_ALLOWED:
                    target["value_rating"] = ov["value_rating"]

        payload["missing_url_count"] = sum(
            1 for it in payload["items"] if it.get("needs_url_attention")
        )
        self._save_job_state(job_id, payload, status=str(row["status"]), error_message=row.get("error_message"))
        return self.get_import_job(job_id)

    async def _enrich_batch_with_llm(
        self,
        batch_items: list[dict[str, Any]],
        *,
        group_id: str = "",
    ) -> dict[int, dict[str, Any]]:
        if self.finops is None or not batch_items:
            return {}
        compact = [
            {
                "index": it["index"],
                "repo_name": it["repo_name"],
                "repo_url": it["repo_url"],
                "snippet": str(it.get("raw_snippet") or it.get("core_purpose") or "")[:360],
            }
            for it in batch_items
        ]
        messages = [
            {
                "role": "system",
                "content": (
                    "你是 GitHub 开源兵器库整理助手。请对输入的开源项目逐项提炼元数据，"
                    "严禁合并或遗漏任何一项！必须返回严格 JSON 数组，每项包含："
                    "index(整数), core_purpose(一句话中文核心用途), use_cases(字符串数组), "
                    "tech_stack(字符串数组), value_rating('HIGH'|'MEDIUM'|'LOW')。"
                ),
            },
            {"role": "user", "content": json.dumps(compact, ensure_ascii=False)},
        ]
        resp = await self.finops.call_chat(
            tier="ECONOMY_FREE",
            module_name="SCREENING",
            messages=messages,
            group_id=group_id,
            temperature=0.1,
        )
        choices = resp.get("data", {}).get("choices") or []
        reply = ""
        if choices and isinstance(choices[0], dict):
            reply = str((choices[0].get("message") or {}).get("content", ""))
        parsed = _extract_json_array(reply)
        out: dict[int, dict[str, Any]] = {}
        for row in parsed:
            if "index" in row:
                try:
                    out[int(row["index"])] = row
                except (TypeError, ValueError):
                    continue
        return out

    def _find_existing_repo_doc(
        self, canonical_repo_key: str, visibility_scope: VisibilityScope
    ) -> dict[str, Any] | None:
        if not canonical_repo_key:
            return None
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    """
                    SELECT id, title, content_md, tags_json, dynamic_metadata_json,
                           source_raw_msg_ids_json, source_att_ids_json, visibility_scope, status
                    FROM kb_documents
                    WHERE visibility_scope = :scope
                      AND status != 'RECYCLE_BIN'
                      AND doc_kind != 'PRIVATE_NOTE'
                      AND json_extract(dynamic_metadata_json, '$.sub_kind') = 'GITHUB_REPO'
                      AND json_extract(dynamic_metadata_json, '$.canonical_repo_key') = :rkey
                    ORDER BY created_at ASC
                    LIMIT 1
                    """
                ),
                {"scope": visibility_scope, "rkey": canonical_repo_key},
            ).mappings().first()
        return dict(row) if row else None

    def _upsert_repo_document(
        self,
        *,
        item: dict[str, Any],
        effective_scope: VisibilityScope,
        job_id: str,
        payload: dict[str, Any],
    ) -> tuple[str, str]:
        """写入或增量合并单个开源项目文档（严格保留既有 PRIVATE_NOTE 私密批注）。"""
        canon_key = str(item.get("canonical_repo_key") or "").strip()
        raw_msg_id = payload.get("source_raw_msg_id")
        att_id = payload.get("source_att_id")
        source_entry = {
            "channel": payload.get("source_channel") or "WEB_UPLOAD",
            "batch_job_id": job_id,
            "raw_msg_id": raw_msg_id,
            "att_id": att_id,
            "snippet": str(item.get("core_purpose") or "")[:160],
            "imported_at": now_cst_iso(),
        }
        new_private_note = str(item.get("private_note_md") or "").strip()

        existing = self._find_existing_repo_doc(canon_key, effective_scope)
        if existing is not None:
            doc_id = str(existing["id"])
            detail = self.isolation.get_document_detail(doc_id) or {}
            existing_private = str(detail.get("private_note_md") or "").strip()
            existing_meta = json.loads(existing.get("dynamic_metadata_json") or "{}")
            existing_tags = json.loads(existing.get("tags_json") or "[]")
            existing_raw_ids = json.loads(existing.get("source_raw_msg_ids_json") or "[]")
            existing_att_ids = json.loads(existing.get("source_att_ids_json") or "[]")

            merged_use_cases = list(
                dict.fromkeys([*(existing_meta.get("use_cases") or []), *(item.get("use_cases") or [])])
            )
            merged_stack = list(
                dict.fromkeys([*(existing_meta.get("tech_stack") or []), *(item.get("tech_stack") or [])])
            )
            merged_tags = list(dict.fromkeys([*existing_tags, *merged_stack, "开源兵器库"]))
            merged_sources = list(existing_meta.get("source_refs") or [])
            merged_sources.append(source_entry)

            merged_raw_ids = list(
                dict.fromkeys([*existing_raw_ids, *([raw_msg_id] if raw_msg_id else [])])
            )
            merged_att_ids = list(
                dict.fromkeys([*existing_att_ids, *([att_id] if att_id else [])])
            )

            merged_item = {
                **item,
                "core_purpose": str(existing_meta.get("core_purpose") or item.get("core_purpose") or ""),
                "use_cases": merged_use_cases,
                "tech_stack": merged_stack,
                "value_rating": existing_meta.get("value_rating") or item.get("value_rating") or "MEDIUM",
                "follow_status": existing_meta.get("follow_status") or item.get("follow_status") or "#待调研",
            }
            if (
                item.get("core_purpose")
                and item["core_purpose"] not in merged_item["core_purpose"]
                and len(merged_item["core_purpose"]) < 360
            ):
                merged_item["core_purpose"] = (
                    f"{merged_item['core_purpose']}；补充：{item['core_purpose']}"
                ).strip("；")

            merged_meta = {
                **existing_meta,
                "sub_kind": "GITHUB_REPO",
                "repo_name": merged_item["repo_name"],
                "repo_url": merged_item["repo_url"] or existing_meta.get("repo_url", ""),
                "canonical_repo_key": canon_key,
                "has_repo_url": bool(merged_item["repo_url"] or existing_meta.get("repo_url")),
                "core_purpose": merged_item["core_purpose"],
                "use_cases": merged_use_cases,
                "tech_stack": merged_stack,
                "value_rating": merged_item["value_rating"],
                "follow_status": merged_item["follow_status"],
                "source_refs": merged_sources[-20:],
            }
            public_md = _format_repo_markdown(merged_item, merged_sources)

            # 严守铁律 #3：增量合并绝不覆盖既有 PRIVATE_NOTE 私密批注
            if effective_scope == "PUBLIC_GROUP":
                if new_private_note and new_private_note not in existing_private:
                    final_private = (
                        f"{existing_private}\n\n{new_private_note}".strip()
                        if existing_private
                        else new_private_note
                    )
                else:
                    final_private = existing_private
                self.isolation.save_dual_track(
                    doc_id=doc_id,
                    title=str(existing["title"]),
                    public_content_md=public_md,
                    private_note_md=final_private,
                    visibility_scope=effective_scope,
                    doc_kind=str(detail.get("doc_kind") or "DOC_ARCHIVE"),
                    topic_name=str(detail.get("topic_name") or "开源项目兵器库"),
                    tags=merged_tags,
                    maturity_status=str(detail.get("maturity_status") or "EMERGING"),
                    source_raw_msg_ids=merged_raw_ids,
                    source_att_ids=merged_att_ids,
                    dynamic_metadata=merged_meta,
                )
            else:
                # PRIVATE_OWNER 文档若已有主人私密批注段落，保留在正文末尾不被覆盖
                orig_content = str(existing.get("content_md") or "")
                preserved_priv_block = ""
                marker = "\n\n## 主人私密批注\n\n"
                if marker in orig_content:
                    preserved_priv_block = orig_content.split(marker, 1)[1].strip()
                final_private = preserved_priv_block
                if new_private_note and new_private_note not in preserved_priv_block:
                    final_private = (
                        f"{preserved_priv_block}\n\n{new_private_note}".strip()
                        if preserved_priv_block
                        else new_private_note
                    )
                self.isolation.save_dual_track(
                    doc_id=doc_id,
                    title=str(existing["title"]),
                    public_content_md=public_md,
                    private_note_md=final_private,
                    visibility_scope=effective_scope,
                    doc_kind=str(detail.get("doc_kind") or "DOC_ARCHIVE"),
                    topic_name=str(detail.get("topic_name") or "开源项目兵器库"),
                    tags=merged_tags,
                    maturity_status=str(detail.get("maturity_status") or "EMERGING"),
                    source_raw_msg_ids=merged_raw_ids,
                    source_att_ids=merged_att_ids,
                    dynamic_metadata=merged_meta,
                )
            return doc_id, "MERGED"

        # 新建独立 GITHUB_REPO 兵器库条目（保持 doc_kind 严格使用 V1 枚举 DOC_ARCHIVE）
        sources = [source_entry]
        meta = {
            "sub_kind": "GITHUB_REPO",
            "repo_name": item["repo_name"],
            "repo_url": item["repo_url"],
            "canonical_repo_key": canon_key,
            "has_repo_url": bool(item.get("has_repo_url")),
            "needs_url_attention": bool(item.get("needs_url_attention")),
            "core_purpose": item["core_purpose"],
            "use_cases": list(item.get("use_cases") or []),
            "tech_stack": list(item.get("tech_stack") or []),
            "value_rating": item.get("value_rating") or "MEDIUM",
            "follow_status": item.get("follow_status") or "#待调研",
            "source_refs": sources,
            "source_line": int(item.get("source_line") or 1),
        }
        tags = list(dict.fromkeys([*(item.get("tech_stack") or []), "开源兵器库"]))
        public_md = _format_repo_markdown(item, sources)
        saved = self.isolation.save_dual_track(
            doc_id=None,
            title=f"[开源] {item['repo_name']}",
            public_content_md=public_md,
            private_note_md=new_private_note,
            visibility_scope=effective_scope,
            doc_kind="DOC_ARCHIVE",
            topic_name="开源项目兵器库",
            tags=tags,
            maturity_status="EMERGING",
            source_raw_msg_ids=[raw_msg_id] if raw_msg_id else [],
            source_att_ids=[att_id] if att_id else [],
            dynamic_metadata=meta,
        )
        return str(saved["id"]), "CREATED"

    async def run_import_job(
        self,
        job_id: str,
        *,
        max_batches: int | None = None,
        use_llm: bool | None = None,
        fallback_zero_token_on_error: bool | None = None,
    ) -> dict[str, Any]:
        """分批执行（或断点续传）GitHub 开源 MD 建档任务，逐批持久化进度。"""
        _row, payload = self._load_job_row(job_id)
        if use_llm is not None:
            payload["use_llm"] = bool(use_llm)
        if fallback_zero_token_on_error is not None:
            payload["fallback_zero_token_on_error"] = bool(fallback_zero_token_on_error)

        batch_size = max(1, int(payload.get("batch_size") or 5))
        default_scope: VisibilityScope = payload.get("default_visibility_scope") or "PRIVATE_OWNER"
        active_use_llm = bool(payload.get("use_llm"))
        allow_fallback = bool(payload.get("fallback_zero_token_on_error"))
        items: list[dict[str, Any]] = payload["items"]

        pending_indices = [
            i for i, it in enumerate(items) if it.get("status") in ("PENDING", "FAILED")
        ]
        if not pending_indices:
            self._save_job_state(job_id, payload, status="SUCCEEDED", error_message=None)
            return self.get_import_job(job_id)

        self._save_job_state(job_id, payload, status="RUNNING", error_message=None, bump_attempts=True)

        for batches_executed, start in enumerate(range(0, len(pending_indices), batch_size)):
            if max_batches is not None and batches_executed >= max_batches:
                break
            batch_idx_list = pending_indices[start : start + batch_size]
            batch_objs = [items[i] for i in batch_idx_list]

            llm_enriched: dict[int, dict[str, Any]] = {}
            if active_use_llm and self.finops is not None:
                try:
                    llm_enriched = await self._enrich_batch_with_llm(batch_objs)
                except (BudgetTrippedError, ProviderUnavailableError, RuntimeError) as exc:
                    if not allow_fallback:
                        for i in batch_idx_list:
                            items[i]["status"] = "FAILED"
                            items[i]["error"] = str(exc)
                        payload["cursor"] = batch_idx_list[0]
                        self._save_job_state(
                            job_id,
                            payload,
                            status="FAILED",
                            error_message=f"批次断点暂停（已完成前序批次，可随时续传）：{exc}",
                        )
                        return self.get_import_job(job_id)

            for i in batch_idx_list:
                item = items[i]
                enriched = llm_enriched.get(int(item["index"]))
                if enriched:
                    if enriched.get("core_purpose"):
                        item["core_purpose"] = str(enriched["core_purpose"]).strip()
                    if isinstance(enriched.get("use_cases"), list) and enriched["use_cases"]:
                        item["use_cases"] = [str(u).strip() for u in enriched["use_cases"] if str(u).strip()]
                    if isinstance(enriched.get("tech_stack"), list) and enriched["tech_stack"]:
                        item["tech_stack"] = [str(t).strip() for t in enriched["tech_stack"] if str(t).strip()]
                    if enriched.get("value_rating") in _VALUE_RATING_ALLOWED:
                        item["value_rating"] = enriched["value_rating"]

                eff_scope: VisibilityScope = item.get("visibility_scope") or default_scope
                doc_id, action = self._upsert_repo_document(
                    item=item,
                    effective_scope=eff_scope,
                    job_id=job_id,
                    payload=payload,
                )
                item["status"] = "DONE"
                item["error"] = None
                item["doc_id"] = doc_id
                item["action_taken"] = action
                if action == "CREATED":
                    payload["created_count"] = int(payload.get("created_count") or 0) + 1
                else:
                    payload["merged_count"] = int(payload.get("merged_count") or 0) + 1
                payload["cursor"] = i + 1

            still_left = any(it.get("status") in ("PENDING", "FAILED") for it in items)
            self._save_job_state(
                job_id,
                payload,
                status="QUEUED" if still_left else "SUCCEEDED",
                error_message=None,
            )

        return self.get_import_job(job_id)

    def list_repos(
        self,
        *,
        visibility_scope: str | None = None,
        follow_status: str | None = None,
        tech_stack: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """查询开源项目兵器库条目（严格 0-Token，兼容双轨过滤）。"""
        conditions = [
            "status != 'RECYCLE_BIN'",
            "doc_kind != 'PRIVATE_NOTE'",
            "json_extract(dynamic_metadata_json, '$.sub_kind') = 'GITHUB_REPO'",
        ]
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if visibility_scope in ("PUBLIC_GROUP", "PRIVATE_OWNER"):
            conditions.append("visibility_scope = :scope")
            params["scope"] = visibility_scope
        if follow_status:
            conditions.append("json_extract(dynamic_metadata_json, '$.follow_status') = :fstatus")
            params["fstatus"] = follow_status
        if q and q.strip():
            conditions.append("(title LIKE :kw OR content_md LIKE :kw OR dynamic_metadata_json LIKE :kw)")
            params["kw"] = f"%{q.strip()}%"

        where_sql = " AND ".join(conditions)
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT id, visibility_scope, doc_kind, title, status,
                           topic_name, tags_json, dynamic_metadata_json,
                           created_at, updated_at
                    FROM kb_documents
                    WHERE {where_sql}
                    ORDER BY updated_at DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                params,
            ).mappings().all()

        items: list[dict[str, Any]] = []
        for r in rows:
            meta = json.loads(r["dynamic_metadata_json"] or "{}")
            stack = list(meta.get("tech_stack") or [])
            if (
                tech_stack
                and tech_stack.strip()
                and not any(tech_stack.strip().lower() in str(s).lower() for s in stack)
            ):
                continue
            items.append(
                {
                    "doc_id": r["id"],
                    "visibility_scope": r["visibility_scope"],
                    "doc_kind": r["doc_kind"],
                    "title": r["title"],
                    "status": r["status"],
                    "tags": json.loads(r["tags_json"] or "[]"),
                    "repo_name": meta.get("repo_name", ""),
                    "repo_url": meta.get("repo_url", ""),
                    "canonical_repo_key": meta.get("canonical_repo_key", ""),
                    "has_repo_url": bool(meta.get("has_repo_url")),
                    "core_purpose": meta.get("core_purpose", ""),
                    "use_cases": meta.get("use_cases", []),
                    "tech_stack": stack,
                    "value_rating": meta.get("value_rating", "MEDIUM"),
                    "follow_status": meta.get("follow_status", "#待调研"),
                    "source_refs": meta.get("source_refs", []),
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
            )
        return {"items": items, "count": len(items)}

    def update_repo(
        self,
        doc_id: str,
        *,
        follow_status: str | None = None,
        value_rating: str | None = None,
        repo_url: str | None = None,
        core_purpose: str | None = None,
        use_cases: list[str] | None = None,
        tech_stack: list[str] | None = None,
        private_note_md: str | None = None,
    ) -> dict[str, Any]:
        """更新开源项目兵器库条目属性或私密批注（不越权改变既有隔离轨道）。"""
        detail = self.isolation.get_document_detail(doc_id)
        if detail is None:
            raise ValueError(f"未找到开源项目文档: {doc_id}")
        meta = dict(detail.get("dynamic_metadata") or {})
        if meta.get("sub_kind") != "GITHUB_REPO":
            raise ValueError(f"文档 {doc_id} 不是开源项目兵器库条目")

        if follow_status is not None:
            if follow_status not in _FOLLOW_STATUS_ALLOWED:
                raise ValueError(f"非法跟进状态: {follow_status}")
            meta["follow_status"] = follow_status
        if value_rating is not None:
            if value_rating not in _VALUE_RATING_ALLOWED:
                raise ValueError(f"非法价值评级: {value_rating}")
            meta["value_rating"] = value_rating
        if repo_url is not None:
            std_u, canon_k, is_repo = canonicalize_repo_url(repo_url)
            meta["repo_url"] = std_u
            meta["canonical_repo_key"] = canon_k
            meta["has_repo_url"] = bool(std_u)
            meta["needs_url_attention"] = not is_repo
        if core_purpose is not None:
            meta["core_purpose"] = core_purpose.strip()
        if use_cases is not None:
            meta["use_cases"] = [u.strip() for u in use_cases if u.strip()]
        if tech_stack is not None:
            meta["tech_stack"] = [t.strip() for t in tech_stack if t.strip()]

        scope: VisibilityScope = detail["visibility_scope"]
        existing_private = str(detail.get("private_note_md") or "").strip()
        next_private = existing_private if private_note_md is None else private_note_md.strip()
        item_for_render = {
            "repo_name": meta.get("repo_name") or detail["title"],
            "repo_url": meta.get("repo_url", ""),
            "core_purpose": meta.get("core_purpose", ""),
            "use_cases": meta.get("use_cases", []),
            "tech_stack": meta.get("tech_stack", []),
            "value_rating": meta.get("value_rating", "MEDIUM"),
            "follow_status": meta.get("follow_status", "#待调研"),
        }
        public_md = _format_repo_markdown(item_for_render, list(meta.get("source_refs") or []))
        tags = list(dict.fromkeys([*(meta.get("tech_stack") or []), "开源兵器库"]))
        return self.isolation.save_dual_track(
            doc_id=doc_id,
            title=str(detail["title"]),
            public_content_md=public_md,
            private_note_md=next_private,
            visibility_scope=scope,
            doc_kind=str(detail["doc_kind"]),
            topic_name=str(detail.get("topic_name") or "开源项目兵器库"),
            tags=tags,
            maturity_status=str(detail.get("maturity_status") or "EMERGING"),
            source_raw_msg_ids=list(detail.get("source_raw_msg_ids") or []),
            source_att_ids=list(detail.get("source_att_ids") or []),
            dynamic_metadata=meta,
            sync_external_enabled=bool(detail.get("sync_external_enabled", True)),
        )
