"""本地通用标准 Markdown 单向资产导出适配器（严格防死链、双库目录隔离与 0-Token）。"""

from __future__ import annotations

import hashlib
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import text

from app.adapters.exporters.base import (
    ExportAdapter,
    ExportDocumentPayload,
    ExportResult,
)
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.vectors import VisibilityScope
from app.pipeline.text_utils import now_cst_iso

_SAFE_SLUG_RE = re.compile(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+")
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"})


def slugify_title(title: str, max_len: int = 48) -> str:
    """将中文或英文标题转换为安全跨平台文件名片段。"""
    cleaned = _SAFE_SLUG_RE.sub("_", title.strip()).strip("_")
    return (cleaned or "untitled")[:max_len]


def _scope_subdir(scope: VisibilityScope) -> str:
    return "public" if scope == "PUBLIC_GROUP" else "private"


def _resolve_vault_path_safely(vault_root: Path, rel_path: str) -> Path | None:
    if not rel_path or not rel_path.strip():
        return None
    root_resolved = vault_root.resolve()
    candidate = (root_resolved / rel_path).resolve()
    if root_resolved not in candidate.parents:
        return None
    return candidate


def render_markdown_document(
    payload: ExportDocumentPayload,
    content_md: str,
    exported_attachments: list[dict[str, str]],
) -> str:
    """渲染带标准 YAML Frontmatter 与相对路径附件区块的通用 Markdown 文档。"""
    frontmatter: dict[str, Any] = {
        "doc_id": payload.doc_id,
        "title": payload.title,
        "visibility_scope": payload.visibility_scope,
        "doc_kind": payload.doc_kind,
        "topic": payload.topic_name,
        "tags": payload.tags,
        "maturity_status": payload.maturity_status,
        "status": payload.status,
        "phase": payload.phase,
        "proposer": payload.proposer_name or "匿名成员",
        "created_at": payload.created_at,
        "updated_at": payload.updated_at,
    }
    if payload.visibility_scope == "PRIVATE_OWNER" and payload.parent_doc_id:
        frontmatter["parent_doc_id"] = payload.parent_doc_id
    if payload.dynamic_metadata:
        if payload.dynamic_metadata.get("sub_kind") == "GITHUB_REPO":
            frontmatter["sub_kind"] = "GITHUB_REPO"
            frontmatter["arsenal"] = {
                "repo_name": payload.dynamic_metadata.get("repo_name", ""),
                "repo_url": payload.dynamic_metadata.get("repo_url", ""),
                "tech_stack": payload.dynamic_metadata.get("tech_stack", []),
                "value_rating": payload.dynamic_metadata.get("value_rating", "MEDIUM"),
                "follow_status": payload.dynamic_metadata.get("follow_status", "#待调研"),
            }
        frontmatter["metadata"] = payload.dynamic_metadata

    yaml_block = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
    body = content_md.strip()

    unlinked_lines: list[str] = []
    for att in exported_attachments:
        rel_asset = att["rel_link"]
        fname = att["filename"]
        if rel_asset in body:
            continue
        is_image = Path(fname).suffix.lower() in _IMAGE_EXTS or att["type"] == "IMAGE"
        prefix = "!" if is_image else ""
        unlinked_lines.append(f"- {prefix}[{fname}]({rel_asset})")

    parts = [f"---\n{yaml_block}\n---", f"# {payload.title}", body]
    if unlinked_lines:
        parts.append("## 关联附件\n\n" + "\n".join(unlinked_lines))
    return "\n\n".join(p for p in parts if p).strip() + "\n"


class LocalMarkdownAdapter(ExportAdapter):
    """本地双轨 Markdown 导出器：public/ 与 private/ 分目录，附件统一落 ./assets/ 防死链。"""

    adapter_name = "local_markdown"

    def __init__(self, core_db: CoreDatabaseManager, settings: Settings) -> None:
        self.core_db = core_db
        self.settings = settings

    def _scope_dir(self, scope: VisibilityScope) -> Path:
        return self.settings.markdown_vault_dir / _scope_subdir(scope)

    def _copy_document_assets(
        self,
        scope_dir: Path,
        att_ids: list[str],
        content_md: str,
    ) -> tuple[str, list[dict[str, str]]]:
        """将关联已下载附件复制到对应作用域 ./assets/ 目录并重写正文中潜在的直链引用。"""
        if not att_ids:
            return content_md, []

        clean_ids = [aid.strip() for aid in att_ids if aid and aid.strip()]
        if not clean_ids:
            return content_md, []

        ph = ",".join(f":a_{i}" for i in range(len(clean_ids)))
        params = {f"a_{i}": aid for i, aid in enumerate(clean_ids)}
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT id, attachment_type, original_filename, local_rel_path
                    FROM raw_attachments
                    WHERE id IN ({ph}) AND local_rel_path IS NOT NULL
                    """
                ),
                params,
            ).mappings().all()

        rewritten = content_md
        exported: list[dict[str, str]] = []
        raw_root = self.settings.raw_attachments_dir.resolve()

        for row in rows:
            rel = str(row["local_rel_path"] or "").strip().replace("\\", "/")
            if not rel:
                continue
            src_path = (raw_root / rel).resolve()
            if raw_root not in src_path.parents or not src_path.is_file():
                continue

            dst_path = (scope_dir / "assets" / rel).resolve()
            assets_root = (scope_dir / "assets").resolve()
            if assets_root not in dst_path.parents:
                continue
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            if not dst_path.exists():
                shutil.copy2(src_path, dst_path)

            rel_link = f"./assets/{rel}"
            # 若正文中直接写了 raw_attachments 路径，自动纠偏为通用相对路径 ./assets/
            rewritten = rewritten.replace(f"raw_attachments/{rel}", rel_link)
            rewritten = rewritten.replace(rel, rel_link) if rel_link not in rewritten and rel in rewritten else rewritten

            exported.append(
                {
                    "att_id": str(row["id"]),
                    "type": str(row["attachment_type"]),
                    "filename": str(row["original_filename"] or dst_path.name),
                    "rel_link": rel_link,
                }
            )

        return rewritten, exported

    def export_document(self, payload: ExportDocumentPayload) -> ExportResult:
        """按单条外推开关单向导出本地 Markdown，并维护 external_sync_mappings。"""
        scope_sub = _scope_subdir(payload.visibility_scope)
        vault_root = self.settings.markdown_vault_dir
        vault_root.mkdir(parents=True, exist_ok=True)

        existing = self._get_mapping(payload.doc_id)
        if not payload.sync_external_enabled:
            if existing and existing.get("external_node_id"):
                self._remove_existing_md_file(str(existing["external_node_id"]))
            self._upsert_mapping(
                doc_id=payload.doc_id,
                scope=payload.visibility_scope,
                space_id=scope_sub,
                node_id="",
                sync_status="DELETED",
                content_hash="",
            )
            return ExportResult(
                doc_id=payload.doc_id,
                adapter_name=self.adapter_name,
                visibility_scope=payload.visibility_scope,
                sync_status="DELETED",
                external_space_id=scope_sub,
                external_node_id="",
            )

        scope_dir = self._scope_dir(payload.visibility_scope)
        scope_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{payload.doc_id}_{slugify_title(payload.title)}.md"
        node_rel = f"{scope_sub}/{filename}"

        if existing and existing.get("external_node_id") and existing["external_node_id"] != node_rel:
            self._remove_existing_md_file(str(existing["external_node_id"]))

        rewritten_md, exported_atts = self._copy_document_assets(
            scope_dir, payload.source_att_ids, payload.content_md
        )
        full_md = render_markdown_document(payload, rewritten_md, exported_atts)
        content_hash = hashlib.sha256(full_md.encode("utf-8")).hexdigest()

        target_file = scope_dir / filename
        target_file.write_text(full_md, encoding="utf-8")

        self._upsert_mapping(
            doc_id=payload.doc_id,
            scope=payload.visibility_scope,
            space_id=scope_sub,
            node_id=node_rel,
            sync_status="SYNCED",
            content_hash=content_hash,
        )
        return ExportResult(
            doc_id=payload.doc_id,
            adapter_name=self.adapter_name,
            visibility_scope=payload.visibility_scope,
            sync_status="SYNCED",
            external_space_id=scope_sub,
            external_node_id=node_rel,
            exported_assets=[a["rel_link"] for a in exported_atts],
            content_hash=content_hash,
        )

    def delete_document(
        self,
        doc_id: str,
        visibility_scope: VisibilityScope,
        external_node_id: str = "",
    ) -> bool:
        """安全删除本地 Markdown 副本并更新同步映射为 DELETED。"""
        mapping = self._get_mapping(doc_id)
        node_rel = external_node_id or (str(mapping["external_node_id"]) if mapping else "")
        removed = False
        if node_rel:
            removed = self._remove_existing_md_file(node_rel)
        # 兜底清理同目录下所有以 doc_id_ 开头的残余文件
        scope_dir = self._scope_dir(visibility_scope)
        if scope_dir.exists():
            for candidate in scope_dir.glob(f"{doc_id}_*.md"):
                candidate.unlink(missing_ok=True)
                removed = True

        if mapping:
            self._upsert_mapping(
                doc_id=doc_id,
                scope=visibility_scope,
                space_id=_scope_subdir(visibility_scope),
                node_id="",
                sync_status="DELETED",
                content_hash="",
            )
        return removed

    def health_check(self) -> dict[str, Any]:
        pub_dir = self._scope_dir("PUBLIC_GROUP")
        priv_dir = self._scope_dir("PRIVATE_OWNER")
        return {
            "adapter": self.adapter_name,
            "public_dir": str(pub_dir),
            "private_dir": str(priv_dir),
            "public_md_count": len(list(pub_dir.glob("*.md"))) if pub_dir.exists() else 0,
            "private_md_count": len(list(priv_dir.glob("*.md"))) if priv_dir.exists() else 0,
        }

    def _remove_existing_md_file(self, node_rel: str) -> bool:
        target = _resolve_vault_path_safely(self.settings.markdown_vault_dir, node_rel)
        if target and target.is_file():
            target.unlink(missing_ok=True)
            return True
        return False

    def _get_mapping(self, doc_id: str) -> dict[str, Any] | None:
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT * FROM external_sync_mappings "
                    "WHERE doc_id = :doc_id AND adapter_name = :adapter LIMIT 1"
                ),
                {"doc_id": doc_id, "adapter": self.adapter_name},
            ).mappings().first()
        return dict(row) if row else None

    def _upsert_mapping(
        self,
        *,
        doc_id: str,
        scope: VisibilityScope,
        space_id: str,
        node_id: str,
        sync_status: str,
        content_hash: str,
    ) -> None:
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            exists = session.execute(
                text(
                    "SELECT id FROM external_sync_mappings "
                    "WHERE doc_id = :doc_id AND adapter_name = :adapter"
                ),
                {"doc_id": doc_id, "adapter": self.adapter_name},
            ).first()
            if exists:
                session.execute(
                    text(
                        """
                        UPDATE external_sync_mappings
                        SET visibility_scope = :scope,
                            external_space_id = :space,
                            external_node_id = :node,
                            sync_status = :st,
                            last_synced_hash = :hash,
                            last_error = NULL,
                            synced_at = CASE WHEN :st = 'SYNCED' THEN :ts ELSE synced_at END,
                            updated_at = :ts
                        WHERE id = :id
                        """
                    ),
                    {
                        "scope": scope,
                        "space": space_id,
                        "node": node_id,
                        "st": sync_status,
                        "hash": content_hash,
                        "ts": now_iso,
                        "id": exists[0],
                    },
                )
            else:
                session.execute(
                    text(
                        """
                        INSERT INTO external_sync_mappings (
                            id, doc_id, adapter_name, visibility_scope,
                            external_space_id, external_node_id, sync_status,
                            last_synced_hash, retry_count, synced_at, updated_at
                        ) VALUES (
                            :id, :doc_id, :adapter, :scope,
                            :space, :node, :st,
                            :hash, 0, :synced_at, :ts
                        )
                        """
                    ),
                    {
                        "id": f"esync_{uuid.uuid4().hex[:14]}",
                        "doc_id": doc_id,
                        "adapter": self.adapter_name,
                        "scope": scope,
                        "space": space_id,
                        "node": node_id,
                        "st": sync_status,
                        "hash": content_hash,
                        "synced_at": now_iso if sync_status == "SYNCED" else None,
                        "ts": now_iso,
                    },
                )
