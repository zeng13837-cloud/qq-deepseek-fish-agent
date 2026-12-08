"""飞书公开/私密双 Wiki 零阻塞单向导出适配器与异步任务引擎（Phase 8 · v1.0.0）。

严格遵守 V1.0 六条代码铁律与 Out of Scope 边界：
1. 仅单向只读外推（本地 SQLite 真相源 -> 飞书双 Wiki 空间），不做双向拉回或飞书多维表格；
2. 敏感凭据（App ID / Secret / Space ID）仅存环境变量 .env，严禁写入数据库或日志；
3. 严守双空间物理隔离（PUBLIC_GROUP -> PUBLIC_SPACE_ID，PRIVATE_OWNER -> PRIVATE_SPACE_ID），
   同源 PRIVATE_NOTE 按 PRIVATE_OWNER 强制分流私密空间；
4. 所有写操作（发布/编辑/废弃/迁移/删库）均走 SQLite async_jobs(EXPORT_SYNC) 非阻塞异步投递，
   未启用或飞书断网限流时 100% 不阻断本地业务。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import re
import threading
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text

from app.adapters.exporters.base import (
    ExportAdapter,
    ExportDocumentPayload,
    ExportResult,
)
from app.config import Settings, is_placeholder_or_empty, mask_secret
from app.db.core import CoreDatabaseManager
from app.db.vectors import VisibilityScope
from app.pipeline.text_utils import now_cst, now_cst_iso
from app.services.account_shield import read_global_pref, write_global_pref

logger = logging.getLogger(__name__)

_FEISHU_API_ROOT = "https://open.feishu.cn/open-apis"
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})
_NOT_FOUND_CODES = frozenset({131002, 131005, 1770002})
_TOKEN_INVALID_CODES = frozenset({99991661, 99991663, 99991664})
_RATE_LIMIT_CODES = frozenset({99991400})

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_TENANT_TOK_RE = re.compile(r"\bt-[A-Za-z0-9._-]{10,}\b")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_MD_ORDERED_RE = re.compile(r"^\d+\.\s+(.+)$")

_CODE_LANG_MAP: dict[str, int] = {
    "plaintext": 1,
    "text": 1,
    "txt": 1,
    "bash": 7,
    "sh": 7,
    "shell": 7,
    "c": 10,
    "cpp": 9,
    "css": 12,
    "go": 22,
    "html": 24,
    "java": 29,
    "javascript": 30,
    "js": 30,
    "json": 28,
    "markdown": 39,
    "md": 39,
    "powershell": 46,
    "python": 49,
    "py": 49,
    "rust": 53,
    "sql": 56,
    "ts": 63,
    "typescript": 63,
    "xml": 66,
    "yaml": 67,
    "yml": 67,
}


def sanitize_feishu_error(raw: str, *extra_secrets: str) -> str:
    """擦除任何潜在密钥/Token，防止写库或返回前端时泄露敏感凭据。"""
    cleaned = str(raw or "")
    for sec in extra_secrets:
        if sec and len(sec.strip()) >= 4:
            cleaned = cleaned.replace(sec.strip(), "[REDACTED_SECRET]")
    cleaned = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", cleaned)
    cleaned = _TENANT_TOK_RE.sub("[REDACTED_TENANT_TOKEN]", cleaned)
    return cleaned[:480]


class FeishuApiError(RuntimeError):
    """飞书开放平台接口调用异常（可区分 404/未配置/鉴权/普通错误）。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        feishu_code: int = 0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.feishu_code = feishu_code

    @property
    def is_not_found(self) -> bool:
        return self.status_code == 404 or self.feishu_code in _NOT_FOUND_CODES


def _parse_retry_after(raw_val: str | None, *, default: int = 3) -> int:
    """安全解析 HTTP Retry-After 请求头（兼容小数秒，兜底 default）。"""
    if raw_val is None:
        return default
    txt = str(raw_val).strip()
    if not txt:
        return default
    try:
        parsed = float(txt)
    except ValueError:
        return default
    whole = int(parsed)
    sec = whole + (1 if parsed > whole else 0)
    return max(1, min(300, sec))


class FeishuRateLimitError(FeishuApiError):
    """飞书限流（HTTP 429 或错误码 99991400）。"""

    def __init__(self, message: str, *, retry_after_sec: int = 3) -> None:
        super().__init__(message, status_code=429, feishu_code=99991400)
        self.retry_after_sec = max(1, int(retry_after_sec))


class FeishuConfigError(ValueError):
    """飞书凭据缺失或双空间 Isolation 校验失败。"""


def _text_block(
    block_type: int,
    field_name: str,
    elements: list[dict[str, Any]],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    inner: dict[str, Any] = {"elements": elements}
    if extra:
        inner.update(extra)
    return {"block_type": block_type, field_name: inner}


def _parse_inline_elements(line: str) -> list[dict[str, Any]]:
    """将含 Markdown 超链接的行内文本转为飞书 text_run 元素数组。"""
    elements: list[dict[str, Any]] = []
    cursor = 0
    for match in _MD_LINK_RE.finditer(line):
        if match.start() > cursor:
            elements.append({"text_run": {"content": line[cursor : match.start()]}})
        label, url = match.group(1), match.group(2)
        elements.append(
            {
                "text_run": {
                    "content": label,
                    "text_element_style": {"link": {"url": url}},
                }
            }
        )
        cursor = match.end()
    if cursor < len(line):
        elements.append({"text_run": {"content": line[cursor:]}})
    if not elements:
        elements.append({"text_run": {"content": line or " "}})
    return elements


class FeishuDocxRenderer:
    """0-LLM 确定性 Markdown -> 飞书 Docx Blocks 渲染器（含双轨密级头与废弃告警块）。"""

    @staticmethod
    def build_node_title(title: str, *, status: str) -> str:
        clean = str(title or "未命名文档").strip()
        if status == "DEPRECATED" and not clean.startswith("[已废弃]"):
            return f"[已废弃] {clean}"[:120]
        return clean[:120]

    @staticmethod
    def compute_payload_hash(
        payload: ExportDocumentPayload,
        *,
        deprecated_reason: str = "",
        superseded_by_doc_id: str | None = None,
    ) -> str:
        canonical = json.dumps(
            {
                "doc_id": payload.doc_id,
                "visibility_scope": payload.visibility_scope,
                "doc_kind": payload.doc_kind,
                "title": payload.title,
                "content_md": payload.content_md,
                "topic_name": payload.topic_name,
                "tags": sorted(payload.tags),
                "maturity_status": payload.maturity_status,
                "source_att_ids": payload.source_att_ids,
                "sync_external_enabled": payload.sync_external_enabled,
                "phase": payload.phase,
                "status": payload.status,
                "deprecated_reason": deprecated_reason,
                "superseded_by_doc_id": superseded_by_doc_id or "",
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def render_blocks(
        cls,
        payload: ExportDocumentPayload,
        *,
        deprecated_reason: str = "",
        superseded_by_doc_id: str | None = None,
    ) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []

        if payload.status == "DEPRECATED":
            dep_lines = [
                f"⚠️ 本文档已于 {payload.updated_at} 标记为过时废弃（DEPRECATED），默认检索已排除。"
            ]
            if deprecated_reason.strip():
                dep_lines.append(f"废弃原因：{deprecated_reason.strip()}")
            if superseded_by_doc_id:
                dep_lines.append(f"替代参考文档 ID：{superseded_by_doc_id}")
            blocks.append(
                _text_block(
                    15,
                    "quote",
                    [{"text_run": {"content": " | ".join(dep_lines)}}],
                )
            )

        scope_tag = (
            "[密级：群公开 PUBLIC_GROUP]"
            if payload.visibility_scope == "PUBLIC_GROUP"
            else "[密级：仅主人私密 PRIVATE_OWNER]"
        )
        tags_str = "、".join(payload.tags) if payload.tags else "无"
        meta_text = (
            f"{scope_tag} | 专题：{payload.topic_name or '未分专题'} | "
            f"成熟度：{payload.maturity_status} | 时期：{payload.phase} | "
            f"标签：{tags_str} | 提出者：{payload.proposer_name or '匿名成员'} | "
            f"来源标识：{payload.doc_id}（由大肥鱼 Web 后台单向同步，飞书侧修改将被覆盖）"
        )
        if payload.visibility_scope == "PRIVATE_OWNER" and payload.parent_doc_id:
            meta_text += f" | 关联公开主文档：{payload.parent_doc_id}"
        blocks.append(_text_block(15, "quote", [{"text_run": {"content": meta_text}}]))
        if isinstance(payload.dynamic_metadata, dict) and payload.dynamic_metadata.get("sub_kind") == "GITHUB_REPO":
            stack_str = "、".join(payload.dynamic_metadata.get("tech_stack") or []) or "待补充"
            arsenal_text = (
                f"🧰 开源项目兵器库 | 仓库：{payload.dynamic_metadata.get('repo_url') or '无标准仓库链'} | "
                f"技术栈：{stack_str} | 价值评级：{payload.dynamic_metadata.get('value_rating') or 'MEDIUM'} | "
                f"跟进状态：{payload.dynamic_metadata.get('follow_status') or '#待调研'}"
            )
            blocks.append(_text_block(15, "quote", [{"text_run": {"content": arsenal_text}}]))
        blocks.append({"block_type": 22, "divider": {}})

        lines = (payload.content_md or "").splitlines()
        i = 0
        while i < len(lines):
            raw_line = lines[i]
            stripped = raw_line.strip()
            if not stripped:
                i += 1
                continue

            if stripped.startswith("```"):
                lang_hint = stripped[3:].strip().lower()
                lang_code = _CODE_LANG_MAP.get(lang_hint, 1)
                code_buf: list[str] = []
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("```"):
                    code_buf.append(lines[i])
                    i += 1
                i += 1
                code_body = "\n".join(code_buf) or " "
                blocks.append(
                    {
                        "block_type": 14,
                        "code": {
                            "elements": [{"text_run": {"content": code_body[:16000]}}],
                            "style": {"language": lang_code, "wrap": True},
                        },
                    }
                )
                continue

            if stripped in ("---", "***", "___"):
                blocks.append({"block_type": 22, "divider": {}})
                i += 1
                continue

            h_match = _MD_HEADING_RE.match(stripped)
            if h_match:
                level = min(6, len(h_match.group(1)))
                btype = 2 + level
                fname = f"heading{level}"
                blocks.append(_text_block(btype, fname, _parse_inline_elements(h_match.group(2).strip())))
                i += 1
                continue

            if stripped.startswith("> "):
                blocks.append(_text_block(15, "quote", _parse_inline_elements(stripped[2:].strip())))
                i += 1
                continue

            if stripped.startswith(("- ", "* ")):
                blocks.append(_text_block(12, "bullet", _parse_inline_elements(stripped[2:].strip())))
                i += 1
                continue

            o_match = _MD_ORDERED_RE.match(stripped)
            if o_match:
                blocks.append(_text_block(13, "ordered", _parse_inline_elements(o_match.group(1).strip())))
                i += 1
                continue

            blocks.append(_text_block(2, "text", _parse_inline_elements(raw_line)))
            i += 1

        return blocks


class FeishuOpenApiClient:
    """飞书开放平台 Wiki v2 / Docx v1 / Drive v1 轻量异步客户端。"""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        min_interval_sec: float = 0.08,
    ) -> None:
        self.settings = settings
        self.http_client_factory = http_client_factory
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self._token_lock = asyncio.Lock()
        self._pace_lock = asyncio.Lock()
        self._last_req_ts = 0.0
        self._tenant_token: str = ""
        self._token_expires_at: float = 0.0

    def _build_client(self, timeout_sec: float = 15.0) -> httpx.AsyncClient:
        if self.http_client_factory is not None:
            return self.http_client_factory()
        proxy_url = self.settings.http_proxy.strip() or None
        return httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_sec, connect=min(5.0, timeout_sec)),
            proxy=proxy_url,
        )

    async def _pace(self) -> None:
        if self.min_interval_sec <= 0:
            return
        async with self._pace_lock:
            now_m = time.monotonic()
            wait = self.min_interval_sec - (now_m - self._last_req_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_req_ts = time.monotonic()

    def clear_token_cache(self) -> None:
        self._tenant_token = ""
        self._token_expires_at = 0.0

    async def get_tenant_access_token(
        self, *, force_refresh: bool = False, timeout_sec: float = 10.0
    ) -> str:
        async with self._token_lock:
            if (
                not force_refresh
                and self._tenant_token
                and time.monotonic() < (self._token_expires_at - 300.0)
            ):
                return self._tenant_token

            app_id = self.settings.feishu_app_id.strip()
            app_secret = self.settings.feishu_app_secret.strip()
            if is_placeholder_or_empty(app_id) or is_placeholder_or_empty(app_secret):
                raise FeishuConfigError("缺少有效的 FEISHU_APP_ID 或 FEISHU_APP_SECRET")

            await self._pace()
            url = f"{_FEISHU_API_ROOT}/auth/v3/tenant_access_token/internal"
            try:
                async with self._build_client(timeout_sec=timeout_sec) as client:
                    resp = await client.post(
                        url,
                        json={"app_id": app_id, "app_secret": app_secret},
                        timeout=timeout_sec,
                    )
            except httpx.HTTPError as exc:
                raise FeishuApiError(
                    sanitize_feishu_error(f"获取飞书 tenant_access_token 网络异常: {exc}", app_secret)
                ) from exc

            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"), default=3)
                raise FeishuRateLimitError("飞书鉴权接口限流 (429)", retry_after_sec=retry_after)

            try:
                payload = resp.json()
            except ValueError as exc:
                raise FeishuApiError(
                    f"飞书鉴权返回非 JSON (HTTP {resp.status_code})",
                    status_code=resp.status_code,
                ) from exc

            code = int(payload.get("code") or 0)
            if resp.status_code >= 400 or code != 0:
                msg = sanitize_feishu_error(
                    f"飞书鉴权失败 code={code}: {payload.get('msg') or resp.text}",
                    app_secret,
                )
                raise FeishuApiError(msg, status_code=resp.status_code, feishu_code=code)

            token = str(payload.get("tenant_access_token") or "").strip()
            expire = int(payload.get("expire") or 7200)
            if not token:
                raise FeishuApiError("飞书鉴权返回空 tenant_access_token")
            self._tenant_token = token
            self._token_expires_at = time.monotonic() + max(60, expire)
            return token

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        for attempt in range(2):
            token = await self.get_tenant_access_token(
                force_refresh=(attempt == 1), timeout_sec=timeout_sec
            )
            await self._pace()
            url = f"{_FEISHU_API_ROOT}{path}"
            headers = {"Authorization": f"Bearer {token}"}
            try:
                async with self._build_client(timeout_sec=timeout_sec) as client:
                    resp = await client.request(
                        method,
                        url,
                        headers=headers,
                        params=params,
                        json=json_body,
                        timeout=timeout_sec,
                    )
            except httpx.HTTPError as exc:
                raise FeishuApiError(
                    sanitize_feishu_error(
                        f"飞书请求 {method} {path} 网络异常: {exc}",
                        self.settings.feishu_app_secret,
                        token,
                    )
                ) from exc

            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"), default=3)
                raise FeishuRateLimitError(
                    f"飞书接口 {path} 触发限流 (429)", retry_after_sec=retry_after
                )

            try:
                body = resp.json()
            except ValueError as exc:
                raise FeishuApiError(
                    f"飞书接口 {path} 返回非 JSON (HTTP {resp.status_code})",
                    status_code=resp.status_code,
                ) from exc

            code = int(body.get("code") or 0)
            if code in _TOKEN_INVALID_CODES and attempt == 0:
                self.clear_token_cache()
                continue
            if code in _RATE_LIMIT_CODES:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"), default=3)
                raise FeishuRateLimitError(
                    f"飞书接口 {path} 限流 code={code}", retry_after_sec=retry_after
                )
            if resp.status_code >= 400 or code != 0:
                msg = sanitize_feishu_error(
                    f"飞书接口 {path} 失败 HTTP={resp.status_code} code={code}: {body.get('msg') or resp.text}",
                    self.settings.feishu_app_secret,
                    token,
                )
                raise FeishuApiError(msg, status_code=resp.status_code, feishu_code=code)
            return body

        raise FeishuApiError(f"飞书接口 {path} 重试鉴权后仍失败")

    async def validate_space(self, space_id: str, *, timeout_sec: float = 5.0) -> dict[str, Any]:
        clean_id = space_id.strip()
        if not clean_id:
            raise FeishuConfigError("Wiki Space ID 不能为空")
        res = await self._request_json(
            "GET", f"/wiki/v2/spaces/{clean_id}", timeout_sec=timeout_sec
        )
        space = (res.get("data") or {}).get("space") or {}
        return {
            "space_id": clean_id,
            "name": str(space.get("name") or mask_secret(clean_id)),
        }

    async def get_wiki_node(self, node_token: str) -> dict[str, Any]:
        res = await self._request_json(
            "GET",
            "/wiki/v2/spaces/get_node",
            params={"token": node_token},
        )
        return dict((res.get("data") or {}).get("node") or {})

    async def create_wiki_node(self, space_id: str, title: str) -> dict[str, Any]:
        res = await self._request_json(
            "POST",
            f"/wiki/v2/spaces/{space_id}/nodes",
            json_body={
                "obj_type": "docx",
                "node_type": "origin",
                "title": title[:120],
            },
        )
        return dict((res.get("data") or {}).get("node") or {})

    async def update_wiki_title(self, space_id: str, node_token: str, title: str) -> None:
        await self._request_json(
            "POST",
            f"/wiki/v2/spaces/{space_id}/nodes/{node_token}/update_title",
            json_body={"title": title[:120]},
        )

    async def delete_wiki_node(self, space_id: str, node_token: str) -> bool:
        if not space_id.strip() or not node_token.strip():
            return False
        try:
            await self._request_json(
                "DELETE",
                f"/wiki/v2/spaces/{space_id.strip()}/nodes/{node_token.strip()}",
            )
            return True
        except FeishuApiError as exc:
            if exc.is_not_found:
                return True
            raise

    async def append_blocks(self, document_id: str, blocks: list[dict[str, Any]]) -> None:
        for idx in range(0, len(blocks), 50):
            batch = blocks[idx : idx + 50]
            if not batch:
                continue
            await self._request_json(
                "POST",
                f"/docx/v1/documents/{document_id}/blocks/{document_id}/children",
                json_body={"children": batch, "index": -1},
            )

    async def replace_docx_content(
        self, document_id: str, blocks: list[dict[str, Any]]
    ) -> None:
        for _ in range(50):
            cur = await self._request_json(
                "GET",
                f"/docx/v1/documents/{document_id}/blocks/{document_id}/children",
                params={"page_size": 500},
            )
            data = cur.get("data") or {}
            existing_items = data.get("items") or []
            if not existing_items:
                break
            await self._request_json(
                "DELETE",
                f"/docx/v1/documents/{document_id}/blocks/{document_id}/children/batch_delete",
                json_body={"start_index": 0, "end_index": len(existing_items)},
            )
            if not data.get("has_more"):
                break

        await self.append_blocks(document_id, blocks)

    async def append_attachment_to_docx(
        self,
        document_id: str,
        *,
        filename: str,
        file_bytes: bytes,
        is_image: bool,
    ) -> str:
        """向飞书 Docx 末尾追加图片或文件块并上传媒体资源，返回绑定后的 file_token。"""
        placeholder_block = {"block_type": 27, "image": {}} if is_image else {"block_type": 23, "file": {}}
        created = await self._request_json(
            "POST",
            f"/docx/v1/documents/{document_id}/blocks/{document_id}/children",
            json_body={"children": [placeholder_block], "index": -1},
        )
        children = (created.get("data") or {}).get("children") or []
        if not children:
            raise FeishuApiError("飞书 Docx 创建附件占位块返回空")
        block_id = str(children[0].get("block_id") or "")
        if not block_id:
            raise FeishuApiError("飞书 Docx 占位块缺少 block_id")

        parent_type = "docx_image" if is_image else "docx_file"
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        upload_url = f"{_FEISHU_API_ROOT}/drive/v1/medias/upload_all"
        up_json: dict[str, Any] = {}
        for attempt in range(2):
            token = await self.get_tenant_access_token(force_refresh=(attempt == 1))
            await self._pace()
            try:
                async with self._build_client(timeout_sec=30.0) as client:
                    resp = await client.post(
                        upload_url,
                        headers={"Authorization": f"Bearer {token}"},
                        data={
                            "file_name": filename,
                            "parent_type": parent_type,
                            "parent_node": block_id,
                            "size": str(len(file_bytes)),
                        },
                        files={"file": (filename, file_bytes, mime)},
                        timeout=30.0,
                    )
            except httpx.HTTPError as exc:
                raise FeishuApiError(
                    sanitize_feishu_error(
                        f"上传飞书媒体失败: {exc}", self.settings.feishu_app_secret, token
                    )
                ) from exc

            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"), default=3)
                raise FeishuRateLimitError("飞书媒体上传触发限流 (429)", retry_after_sec=retry_after)
            try:
                up_json = resp.json()
            except ValueError as exc:
                raise FeishuApiError(
                    f"飞书媒体上传返回非 JSON (HTTP {resp.status_code})",
                    status_code=resp.status_code,
                ) from exc
            up_code = int(up_json.get("code") or 0)
            if up_code in _TOKEN_INVALID_CODES and attempt == 0:
                self.clear_token_cache()
                continue
            if up_code in _RATE_LIMIT_CODES:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"), default=3)
                raise FeishuRateLimitError(
                    f"飞书媒体上传限流 code={up_code}", retry_after_sec=retry_after
                )
            if resp.status_code >= 400 or up_code != 0:
                raise FeishuApiError(
                    sanitize_feishu_error(
                        f"飞书媒体上传失败 code={up_code}: {up_json.get('msg') or resp.text}",
                        self.settings.feishu_app_secret,
                        token,
                    ),
                    status_code=resp.status_code,
                    feishu_code=up_code,
                )
            break
        else:
            raise FeishuApiError("飞书媒体上传重试鉴权后仍失败")

        file_token = str((up_json.get("data") or {}).get("file_token") or "")
        if not file_token:
            raise FeishuApiError("飞书媒体上传未返回 file_token")

        patch_body = (
            {"replace_image": {"token": file_token}}
            if is_image
            else {"replace_file": {"token": file_token}}
        )
        await self._request_json(
            "PATCH",
            f"/docx/v1/documents/{document_id}/blocks/{block_id}",
            json_body=patch_body,
        )
        return file_token


class FeishuWikiSyncService:
    """飞书双 Wiki 异步任务协调器与运行期开关总管（严格零阻塞）。"""

    adapter_name = "feishu_wiki"

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        retry_delays: tuple[float, ...] = (2.0, 8.0, 20.0),
        min_request_interval_sec: float = 0.08,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.client = FeishuOpenApiClient(
            settings,
            http_client_factory=http_client_factory,
            min_interval_sec=min_request_interval_sec,
        )
        self.retry_delays = retry_delays
        self._main_loop: asyncio.AbstractEventLoop | None = None
        self._wake_event: asyncio.Event | None = None
        self._idle_cond = threading.Event()
        self._idle_cond.set()
        self._worker_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._doc_locks: dict[str, asyncio.Lock] = {}
        self._in_flight_count = 0

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """在 FastAPI lifespan 启动阶段绑定主事件循环并拉起常驻 Worker。"""
        self._main_loop = loop
        self._stopping = False
        if self._wake_event is None:
            self._wake_event = asyncio.Event()
        self._refresh_idle_state()
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = loop.create_task(
                self._worker_loop(), name="feishu_wiki_export_worker"
            )
            self._notify_worker()

    def _notify_worker(self) -> None:
        loop = self._main_loop
        ev = self._wake_event
        if loop is None or ev is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            ev.set()
        else:
            loop.call_soon_threadsafe(ev.set)

    def _lock_for_doc(self, doc_id: str) -> asyncio.Lock:
        lock = self._doc_locks.get(doc_id)
        if lock is None:
            lock = asyncio.Lock()
            self._doc_locks[doc_id] = lock
        return lock

    # ------------------------------------------------------------------
    # 运行态开关与凭据校验（仅非敏感偏好写 _feishu_prefs，凭据仅读 .env）
    # ------------------------------------------------------------------

    def is_runtime_enabled(self) -> bool:
        prefs = read_global_pref(
            self.core_db,
            "_feishu_prefs",
            lambda: {"enabled": bool(self.settings.feishu_enabled)},
        )
        if "enabled" in prefs:
            return bool(prefs["enabled"])
        return bool(self.settings.feishu_enabled)

    def validate_credentials(self) -> tuple[bool, list[str], bool]:
        """校验 .env 飞书 4 项凭据完备性及双空间隔离性。"""
        missing: list[str] = []
        if is_placeholder_or_empty(self.settings.feishu_app_id):
            missing.append("FEISHU_APP_ID")
        if is_placeholder_or_empty(self.settings.feishu_app_secret):
            missing.append("FEISHU_APP_SECRET")
        pub_id = self.settings.feishu_public_space_id.strip()
        priv_id = self.settings.feishu_private_space_id.strip()
        if is_placeholder_or_empty(pub_id):
            missing.append("FEISHU_PUBLIC_SPACE_ID")
        if is_placeholder_or_empty(priv_id):
            missing.append("FEISHU_PRIVATE_SPACE_ID")

        isolation_valid = bool(pub_id and priv_id and pub_id != priv_id)
        return (len(missing) == 0 and isolation_valid), missing, isolation_valid

    def target_space_for_scope(self, scope: VisibilityScope) -> str:
        pub_id = self.settings.feishu_public_space_id.strip()
        priv_id = self.settings.feishu_private_space_id.strip()
        ok, missing, iso_ok = self.validate_credentials()
        if not ok:
            if not iso_ok and pub_id and priv_id:
                raise FeishuConfigError(
                    "FEISHU_PUBLIC_SPACE_ID 与 FEISHU_PRIVATE_SPACE_ID 不得相同（严禁破坏双空间隔离）"
                )
            raise FeishuConfigError(f"缺少飞书环境变量配置: {', '.join(missing)}")
        return pub_id if scope == "PUBLIC_GROUP" else priv_id

    def set_runtime_enabled(self, enabled: bool, *, actor: str = "admin") -> dict[str, Any]:
        if enabled:
            ok, missing, iso_ok = self.validate_credentials()
            if not ok:
                if not iso_ok and not missing:
                    raise FeishuConfigError(
                        "公开与私密 Wiki Space ID 不可相同，拒绝启用飞书同步"
                    )
                raise FeishuConfigError(
                    f"deploy/.env 缺少飞书凭据 ({', '.join(missing)})，无法开启飞书双 Wiki 同步"
                )

        now_iso = now_cst_iso()
        write_global_pref(
            self.core_db,
            "_feishu_prefs",
            {
                "enabled": bool(enabled),
                "updated_at": now_iso,
                "updated_by": actor,
            },
        )
        with self.core_db.profile_lock, self.core_db.session() as session:
            if not enabled:
                session.execute(
                    text(
                        "UPDATE async_jobs SET status = 'CANCELLED', "
                        "error_message = '飞书同步开关已暂停', updated_at = :ts "
                        "WHERE job_type = 'EXPORT_SYNC' AND status = 'QUEUED'"
                    ),
                    {"ts": now_iso},
                )
        if enabled:
            self._notify_worker()
        return self.get_status_summary()

    def get_status_summary(self) -> dict[str, Any]:
        ok, missing, iso_ok = self.validate_credentials()
        enabled = self.is_runtime_enabled()

        with self.core_db.session() as session:
            map_rows = session.execute(
                text(
                    "SELECT sync_status, COUNT(*) AS cnt "
                    "FROM external_sync_mappings WHERE adapter_name = :adapter "
                    "GROUP BY sync_status"
                ),
                {"adapter": self.adapter_name},
            ).mappings().all()
            job_rows = session.execute(
                text(
                    "SELECT status, COUNT(*) AS cnt "
                    "FROM async_jobs WHERE job_type = 'EXPORT_SYNC' "
                    "GROUP BY status"
                )
            ).mappings().all()
            failed_rows = session.execute(
                text(
                    """
                    SELECT m.doc_id, m.visibility_scope, m.external_space_id,
                           m.external_node_id, m.last_error, m.retry_count, m.updated_at,
                           d.title, d.status AS doc_status
                    FROM external_sync_mappings m
                    JOIN kb_documents d ON d.id = m.doc_id
                    WHERE m.adapter_name = :adapter AND m.sync_status = 'FAILED'
                    ORDER BY m.updated_at DESC
                    LIMIT 25
                    """
                ),
                {"adapter": self.adapter_name},
            ).mappings().all()
            backfill_candidates = session.execute(
                text(
                    """
                    SELECT COUNT(*) FROM kb_documents d
                    WHERE d.status IN ('PUBLISHED', 'DEPRECATED')
                      AND d.sync_external_enabled = 1
                      AND NOT EXISTS (
                          SELECT 1 FROM external_sync_mappings m
                          WHERE m.doc_id = d.id
                            AND m.adapter_name = :adapter
                            AND m.sync_status IN ('SYNCED', 'PENDING', 'FAILED')
                      )
                    """
                ),
                {"adapter": self.adapter_name},
            ).scalar_one()

        map_counts = {str(r["sync_status"]): int(r["cnt"]) for r in map_rows}
        job_counts = {str(r["status"]): int(r["cnt"]) for r in job_rows}

        return {
            "adapter_name": self.adapter_name,
            "runtime_enabled": enabled,
            "env_default_enabled": bool(self.settings.feishu_enabled),
            "credentials_configured": ok,
            "missing_env_vars": missing,
            "space_isolation_valid": iso_ok,
            "masked_config": {
                "app_id": mask_secret(self.settings.feishu_app_id),
                "app_secret": mask_secret(self.settings.feishu_app_secret),
                "public_space_id": mask_secret(self.settings.feishu_public_space_id),
                "private_space_id": mask_secret(self.settings.feishu_private_space_id),
                "max_attachment_mb": self.settings.feishu_max_attachment_mb,
            },
            "mapping_counts": {
                "SYNCED": map_counts.get("SYNCED", 0),
                "PENDING": map_counts.get("PENDING", 0),
                "FAILED": map_counts.get("FAILED", 0),
                "DELETED": map_counts.get("DELETED", 0),
            },
            "queue_stats": {
                "queued": job_counts.get("QUEUED", 0),
                "running": job_counts.get("RUNNING", 0),
                "succeeded": job_counts.get("SUCCEEDED", 0),
                "failed": job_counts.get("FAILED", 0),
            },
            "backfill_pending_count": int(backfill_candidates or 0),
            "failed_items": [dict(r) for r in failed_rows],
        }

    async def test_connection(self, *, timeout_sec: float = 8.0) -> dict[str, Any]:
        started = time.perf_counter()
        ok, missing, iso_ok = self.validate_credentials()
        if not ok:
            reason = (
                "公开与私密 Space ID 相同，违反双空间隔离原则"
                if (not iso_ok and not missing)
                else f"缺少必要环境变量：{', '.join(missing)}"
            )
            return {
                "ok": False,
                "public_ok": False,
                "private_ok": False,
                "public_space": None,
                "private_space": None,
                "error": reason,
                "latency_ms": 0,
            }

        pub_id = self.settings.feishu_public_space_id.strip()
        priv_id = self.settings.feishu_private_space_id.strip()

        async def _probe() -> tuple[Any, Any]:
            await self.client.get_tenant_access_token(timeout_sec=timeout_sec)
            return await asyncio.gather(
                self.client.validate_space(pub_id, timeout_sec=timeout_sec),
                self.client.validate_space(priv_id, timeout_sec=timeout_sec),
                return_exceptions=True,
            )

        try:
            pub_res, priv_res = await asyncio.wait_for(_probe(), timeout=timeout_sec)
        except TimeoutError:
            elapsed = int((time.perf_counter() - started) * 1000)
            return {
                "ok": False,
                "public_ok": False,
                "private_ok": False,
                "public_space": None,
                "private_space": None,
                "error": f"飞书连通探测超时（>{timeout_sec:.1f}s），请检查网络或代理设置",
                "latency_ms": elapsed,
            }
        except Exception as exc:  # noqa: BLE001
            elapsed = int((time.perf_counter() - started) * 1000)
            err_detail = str(exc).strip() or type(exc).__name__
            return {
                "ok": False,
                "public_ok": False,
                "private_ok": False,
                "public_space": None,
                "private_space": None,
                "error": sanitize_feishu_error(
                    f"连通测试异常: {err_detail}", self.settings.feishu_app_secret
                ),
                "latency_ms": elapsed,
            }

        elapsed = int((time.perf_counter() - started) * 1000)
        pub_ok = isinstance(pub_res, dict)
        priv_ok = isinstance(priv_res, dict)
        errors: list[str] = []
        if not pub_ok:
            errors.append(f"公开空间校验失败({pub_res})")
        if not priv_ok:
            errors.append(f"私密空间校验失败({priv_res})")
        return {
            "ok": pub_ok and priv_ok,
            "public_ok": pub_ok,
            "private_ok": priv_ok,
            "public_space": pub_res if pub_ok else None,
            "private_space": priv_res if priv_ok else None,
            "error": sanitize_feishu_error("; ".join(errors), self.settings.feishu_app_secret)
            if errors
            else None,
            "latency_ms": elapsed,
        }

    async def preflight_probe(self) -> dict[str, Any]:
        """供 PreflightService 调用的短超时非阻塞飞书检查（绝不阻断本地核心流程）。"""
        enabled = self.is_runtime_enabled()
        ok, missing, iso_ok = self.validate_credentials()
        if not enabled:
            return {
                "status": "pass",
                "blocking": False,
                "summary": "飞书双 Wiki 同步未启用（纯本地 + Markdown 双轨模式 0 阻塞运行）",
                "details": {
                    "runtime_enabled": False,
                    "credentials_configured": ok,
                    "missing_env_vars": missing,
                },
                "remediation": "",
            }

        if not ok:
            msg = (
                "飞书公开与私密 Space ID 不可相同，已阻止跨空间同步"
                if (not iso_ok and not missing)
                else f"飞书已启用但缺少凭据：{', '.join(missing)}"
            )
            return {
                "status": "warn",
                "blocking": False,
                "summary": msg,
                "details": {
                    "runtime_enabled": True,
                    "credentials_configured": False,
                    "missing_env_vars": missing,
                    "space_isolation_valid": iso_ok,
                },
                "remediation": "在 deploy/.env 配齐 FEISHU_APP_ID / FEISHU_APP_SECRET 与两个独立的 Wiki Space ID。",
            }

        conn = await self.test_connection(timeout_sec=4.2)
        if conn["ok"]:
            return {
                "status": "pass",
                "blocking": False,
                "summary": f"飞书公开/私密双 Wiki 空间连通正常（{conn['latency_ms']} ms）",
                "details": {
                    "runtime_enabled": True,
                    "credentials_configured": True,
                    "public_ok": True,
                    "private_ok": True,
                    "latency_ms": conn["latency_ms"],
                },
                "remediation": "",
            }

        return {
            "status": "warn",
            "blocking": False,
            "summary": "飞书双 Wiki 连通或权限校验未通过（不影响本地 Markdown 与知识库写入）",
            "details": {
                "runtime_enabled": True,
                "credentials_configured": True,
                "public_ok": conn["public_ok"],
                "private_ok": conn["private_ok"],
                "error": conn["error"],
                "latency_ms": conn["latency_ms"],
            },
            "remediation": "请核查飞书自建应用凭证及是否已将应用机器人加入公开/私密两个 Wiki 空间管理员。",
        }

    # ------------------------------------------------------------------
    # 同步入队接口（给同步/异步 Isolation 层调用，0 网络 I/O，绝不阻塞）
    # ------------------------------------------------------------------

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
        last_error: str | None = None,
        retry_count: int | None = None,
    ) -> None:
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            exists = session.execute(
                text(
                    "SELECT id, retry_count FROM external_sync_mappings "
                    "WHERE doc_id = :doc_id AND adapter_name = :adapter"
                ),
                {"doc_id": doc_id, "adapter": self.adapter_name},
            ).first()
            if exists:
                next_retry = retry_count if retry_count is not None else int(exists[1] or 0)
                session.execute(
                    text(
                        """
                        UPDATE external_sync_mappings
                        SET visibility_scope = :scope,
                            external_space_id = :space,
                            external_node_id = :node,
                            sync_status = :st,
                            last_synced_hash = CASE WHEN :hash != '' THEN :hash ELSE last_synced_hash END,
                            last_error = :err,
                            retry_count = :rc,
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
                        "err": last_error,
                        "rc": next_retry,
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
                            last_synced_hash, last_error, retry_count, synced_at, updated_at
                        ) VALUES (
                            :id, :doc_id, :adapter, :scope,
                            :space, :node, :st,
                            :hash, :err, :rc, :synced_at, :ts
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
                        "err": last_error,
                        "rc": retry_count if retry_count is not None else 0,
                        "synced_at": now_iso if sync_status == "SYNCED" else None,
                        "ts": now_iso,
                    },
                )

    def _cancel_queued_jobs(
        self,
        session: Any,
        *,
        doc_id: str,
        now_iso: str,
        reason: str,
        cancel_failed_delete_node: str | None = None,
    ) -> None:
        if not doc_id:
            return
        rows = session.execute(
            text(
                "SELECT id, status, payload_json FROM async_jobs "
                "WHERE job_type = 'EXPORT_SYNC' AND status IN ('QUEUED', 'FAILED')"
            )
        ).mappings().all()
        for row in rows:
            try:
                p = json.loads(str(row["payload_json"] or "{}"))
            except ValueError:
                continue
            if p.get("doc_id") != doc_id:
                continue
            row_status = str(row["status"])
            row_action = str(p.get("action") or "UPSERT")
            should_cancel = (row_status == "QUEUED" and row_action == "UPSERT") or (
                cancel_failed_delete_node is not None
                and row_status == "FAILED"
                and row_action == "DELETE"
                and str(p.get("target_node_token") or "") == cancel_failed_delete_node
            )
            if should_cancel:
                session.execute(
                    text(
                        "UPDATE async_jobs SET status = 'CANCELLED', "
                        "error_message = :reason, updated_at = :ts WHERE id = :id"
                    ),
                    {"reason": reason, "ts": now_iso, "id": row["id"]},
                )

    def _enqueue_job(self, job_payload: dict[str, Any]) -> str:
        job_id = f"job_exp_{uuid.uuid4().hex[:12]}"
        now_iso = now_cst_iso()
        doc_id = str(job_payload.get("doc_id") or "")
        action = str(job_payload.get("action") or "UPSERT")

        with self.core_db.session() as session:
            # 同文档新 UPSERT 或 DELETE 入队时，立即取消旧 QUEUED UPSERT；重试 DELETE 时顺带收敛同节点旧 FAILED DELETE
            if doc_id and action in {"UPSERT", "DELETE"}:
                cancel_reason = (
                    "已被同文档更新队列合并"
                    if action == "UPSERT"
                    else "已被同文档删除或回收任务取消"
                )
                failed_node = (
                    str(job_payload.get("target_node_token") or "")
                    if action == "DELETE"
                    else None
                )
                self._cancel_queued_jobs(
                    session,
                    doc_id=doc_id,
                    now_iso=now_iso,
                    reason=cancel_reason,
                    cancel_failed_delete_node=failed_node,
                )

            session.execute(
                text(
                    """
                    INSERT INTO async_jobs (
                        id, job_type, payload_json, status, progress_pct,
                        attempts, max_attempts, next_run_at, created_at, updated_at
                    ) VALUES (
                        :id, 'EXPORT_SYNC', :payload, 'QUEUED', 0,
                        0, 3, :now_iso, :now_iso, :now_iso
                    )
                    """
                ),
                {
                    "id": job_id,
                    "payload": json.dumps(job_payload, ensure_ascii=False),
                    "now_iso": now_iso,
                },
            )
        self._idle_cond.clear()
        self._notify_worker()
        return job_id

    def enqueue_export(
        self,
        payload: ExportDocumentPayload,
        *,
        force: bool = False,
    ) -> ExportResult:
        if not self.is_runtime_enabled():
            return ExportResult(
                doc_id=payload.doc_id,
                adapter_name=self.adapter_name,
                visibility_scope=payload.visibility_scope,
                sync_status="SKIPPED",
                external_space_id="",
                external_node_id="",
            )

        existing = self._get_mapping(payload.doc_id)
        try:
            target_space_id = self.target_space_for_scope(payload.visibility_scope)
        except FeishuConfigError as exc:
            err = str(exc)
            self._upsert_mapping(
                doc_id=payload.doc_id,
                scope=payload.visibility_scope,
                space_id="",
                node_id=str(existing["external_node_id"]) if existing else "",
                sync_status="FAILED",
                content_hash="",
                last_error=err,
            )
            return ExportResult(
                doc_id=payload.doc_id,
                adapter_name=self.adapter_name,
                visibility_scope=payload.visibility_scope,
                sync_status="FAILED",
                external_space_id="",
                external_node_id="",
                error=err,
            )

        # 单条外推开关关闭：若此前曾同步过节点，则异步撤回删除；否则静默标记 DELETED
        if not payload.sync_external_enabled:
            old_node = str(existing["external_node_id"]) if existing else ""
            old_space = str(existing["external_space_id"] or target_space_id) if existing else target_space_id
            if old_node:
                self.enqueue_delete(payload.doc_id, payload.visibility_scope, external_node_id=old_node)
                return ExportResult(
                    doc_id=payload.doc_id,
                    adapter_name=self.adapter_name,
                    visibility_scope=payload.visibility_scope,
                    sync_status="PENDING",
                    external_space_id=old_space,
                    external_node_id=old_node,
                )
            self._upsert_mapping(
                doc_id=payload.doc_id,
                scope=payload.visibility_scope,
                space_id=target_space_id,
                node_id="",
                sync_status="DELETED",
                content_hash="",
                last_error=None,
            )
            return ExportResult(
                doc_id=payload.doc_id,
                adapter_name=self.adapter_name,
                visibility_scope=payload.visibility_scope,
                sync_status="DELETED",
                external_space_id=target_space_id,
                external_node_id="",
            )

        # 读取最新废弃原因/替代文档（因 deprecate_document 在事务提交后读取行前已更新字段）
        dep_reason = ""
        superseded_by: str | None = None
        with self.core_db.session() as session:
            doc_extra = session.execute(
                text(
                    "SELECT deprecated_reason, superseded_by_doc_id FROM kb_documents WHERE id = :id"
                ),
                {"id": payload.doc_id},
            ).mappings().first()
            if doc_extra:
                dep_reason = str(doc_extra["deprecated_reason"] or "")
                superseded_by = (
                    str(doc_extra["superseded_by_doc_id"])
                    if doc_extra["superseded_by_doc_id"]
                    else None
                )

        content_hash = FeishuDocxRenderer.compute_payload_hash(
            payload,
            deprecated_reason=dep_reason,
            superseded_by_doc_id=superseded_by,
        )
        existing_node = str(existing["external_node_id"]) if existing else ""
        existing_space = str(existing["external_space_id"]) if existing else ""
        if (
            not force
            and existing
            and existing.get("sync_status") == "SYNCED"
            and existing.get("last_synced_hash") == content_hash
            and existing_space == target_space_id
            and existing_node
        ):
            return ExportResult(
                doc_id=payload.doc_id,
                adapter_name=self.adapter_name,
                visibility_scope=payload.visibility_scope,
                sync_status="SYNCED",
                external_space_id=target_space_id,
                external_node_id=existing_node,
                content_hash=content_hash,
            )

        self._upsert_mapping(
            doc_id=payload.doc_id,
            scope=payload.visibility_scope,
            space_id=target_space_id,
            node_id=existing_node if existing_space == target_space_id else "",
            sync_status="PENDING",
            content_hash="",
            last_error=None,
            retry_count=0 if force else None,
        )
        self._enqueue_job(
            {
                "action": "UPSERT",
                "doc_id": payload.doc_id,
                "visibility_scope": payload.visibility_scope,
                "target_space_id": target_space_id,
                "content_hash": content_hash,
                "deprecated_reason": dep_reason,
                "superseded_by_doc_id": superseded_by,
                "doc_snapshot": {
                    "doc_id": payload.doc_id,
                    "visibility_scope": payload.visibility_scope,
                    "doc_kind": payload.doc_kind,
                    "title": payload.title,
                    "content_md": payload.content_md,
                    "topic_name": payload.topic_name,
                    "tags": list(payload.tags),
                    "maturity_status": payload.maturity_status,
                    "proposer_name": payload.proposer_name,
                    "source_raw_msg_ids": list(payload.source_raw_msg_ids),
                    "source_att_ids": list(payload.source_att_ids),
                    "dynamic_metadata": dict(payload.dynamic_metadata),
                    "sync_external_enabled": payload.sync_external_enabled,
                    "phase": payload.phase,
                    "status": payload.status,
                    "created_at": payload.created_at,
                    "updated_at": payload.updated_at,
                    "parent_doc_id": payload.parent_doc_id,
                },
            }
        )
        return ExportResult(
            doc_id=payload.doc_id,
            adapter_name=self.adapter_name,
            visibility_scope=payload.visibility_scope,
            sync_status="PENDING",
            external_space_id=target_space_id,
            external_node_id=existing_node if existing_space == target_space_id else "",
            content_hash=content_hash,
        )

    def enqueue_delete(
        self,
        doc_id: str,
        visibility_scope: VisibilityScope,
        external_node_id: str = "",
    ) -> bool:
        mapping = self._get_mapping(doc_id)
        node_token = (external_node_id or (str(mapping["external_node_id"]) if mapping else "")).strip()
        space_id = (
            str(mapping["external_space_id"]).strip()
            if mapping and mapping.get("external_space_id")
            else ""
        )
        if not space_id:
            try:
                space_id = self.target_space_for_scope(visibility_scope)
            except FeishuConfigError:
                space_id = ""

        # 无论飞书开关/凭据/远端节点状态如何，均先取消尚未执行的同文档 QUEUED UPSERT，杜绝删库后复活空节点
        with self.core_db.session() as session:
            self._cancel_queued_jobs(
                session,
                doc_id=doc_id,
                now_iso=now_cst_iso(),
                reason="文档已移入回收站、彻底清除或关闭同步，取消陈旧排队任务",
            )

        if not node_token or not space_id:
            if mapping:
                self._upsert_mapping(
                    doc_id=doc_id,
                    scope=visibility_scope,
                    space_id=space_id,
                    node_id="",
                    sync_status="DELETED",
                    content_hash="",
                    last_error=None,
                )
            return False

        if not self.is_runtime_enabled():
            # 即使总开关当前关闭，若无外推必要也跳过网络请求
            return False

        self._upsert_mapping(
            doc_id=doc_id,
            scope=visibility_scope,
            space_id=space_id,
            node_id=node_token,
            sync_status="PENDING",
            content_hash="",
            last_error=None,
        )
        self._enqueue_job(
            {
                "action": "DELETE",
                "doc_id": doc_id,
                "visibility_scope": visibility_scope,
                "target_space_id": space_id,
                "target_node_token": node_token,
            }
        )
        return True

    def _build_payload_from_row(self, doc: dict[str, Any]) -> ExportDocumentPayload:
        proposer_name = "匿名成员"
        pid = doc.get("proposer_qq_id")
        if pid:
            with self.core_db.session() as session:
                m = session.execute(
                    text(
                        "SELECT COALESCE(NULLIF(custom_alias, ''), NULLIF(latest_nickname, ''), '匿名成员') "
                        "FROM member_identities WHERE qq_user_id = :q"
                    ),
                    {"q": pid},
                ).scalar_one_or_none()
                if m:
                    proposer_name = str(m)
        return ExportDocumentPayload(
            doc_id=str(doc["id"]),
            visibility_scope=doc["visibility_scope"],
            doc_kind=str(doc["doc_kind"]),
            title=str(doc["title"]),
            content_md=str(doc["content_md"]),
            topic_name=str(doc["topic_name"]),
            tags=json.loads(doc["tags_json"] or "[]"),
            maturity_status=str(doc["maturity_status"]),
            proposer_name=proposer_name,
            source_raw_msg_ids=json.loads(doc["source_raw_msg_ids_json"] or "[]"),
            source_att_ids=json.loads(doc["source_att_ids_json"] or "[]"),
            dynamic_metadata=json.loads(doc["dynamic_metadata_json"] or "{}"),
            sync_external_enabled=bool(doc["sync_external_enabled"]),
            phase=str(doc["phase"]),
            status=str(doc["status"]),
            created_at=str(doc["created_at"]),
            updated_at=str(doc["updated_at"]),
            parent_doc_id=doc.get("parent_doc_id"),
        )

    def backfill_pending(
        self, *, visibility_scope: VisibilityScope | None = None, limit: int = 100
    ) -> dict[str, Any]:
        if not self.is_runtime_enabled():
            raise FeishuConfigError("飞书双 Wiki 同步开关未开启，无法批量补推")
        self.target_space_for_scope("PUBLIC_GROUP")

        scope_sql = "AND d.visibility_scope = :scope" if visibility_scope else ""
        params: dict[str, Any] = {"adapter": self.adapter_name, "limit": max(1, min(int(limit), 500))}
        if visibility_scope:
            params["scope"] = visibility_scope

        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT d.* FROM kb_documents d
                    WHERE d.status IN ('PUBLISHED', 'DEPRECATED')
                      AND d.sync_external_enabled = 1
                      {scope_sql}
                      AND NOT EXISTS (
                          SELECT 1 FROM external_sync_mappings m
                          WHERE m.doc_id = d.id
                            AND m.adapter_name = :adapter
                            AND m.sync_status IN ('SYNCED', 'PENDING', 'FAILED')
                      )
                    ORDER BY d.updated_at ASC
                    LIMIT :limit
                    """
                ),
                params,
            ).mappings().all()

        queued_doc_ids: list[str] = []
        for row in rows:
            res = self.enqueue_export(self._build_payload_from_row(dict(row)), force=True)
            if res.sync_status in {"PENDING", "SYNCED"}:
                queued_doc_ids.append(res.doc_id)

        return {
            "enqueued_count": len(queued_doc_ids),
            "doc_ids": queued_doc_ids,
        }

    def retry_failed(self, *, doc_ids: list[str] | None = None) -> dict[str, Any]:
        if not self.is_runtime_enabled():
            raise FeishuConfigError("飞书双 Wiki 同步开关未开启，请先启用后再重试")

        filter_sql = ""
        params: dict[str, Any] = {"adapter": self.adapter_name}
        doc_filter_set = set(doc_ids) if doc_ids else None
        if doc_ids:
            ph = ",".join(f":d_{i}" for i in range(len(doc_ids)))
            for i, did in enumerate(doc_ids):
                params[f"d_{i}"] = did
            filter_sql = f"AND m.doc_id IN ({ph})"

        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT d.*, m.visibility_scope AS m_scope, m.external_node_id AS m_node
                    FROM external_sync_mappings m
                    JOIN kb_documents d ON d.id = m.doc_id
                    WHERE m.adapter_name = :adapter
                      AND m.sync_status = 'FAILED'
                      {filter_sql}
                    ORDER BY m.updated_at DESC
                    LIMIT 200
                    """
                ),
                params,
            ).mappings().all()
            failed_delete_jobs = session.execute(
                text(
                    "SELECT id, payload_json FROM async_jobs "
                    "WHERE job_type = 'EXPORT_SYNC' AND status = 'FAILED' "
                    "ORDER BY updated_at DESC LIMIT 200"
                )
            ).mappings().all()

        retried_ids: list[str] = []
        retried_delete_keys: set[tuple[str, str]] = set()
        for r in rows:
            doc_dict = dict(r)
            did = str(doc_dict["id"])
            if doc_dict["status"] == "RECYCLE_BIN" or not bool(doc_dict["sync_external_enabled"]):
                node_tok = str(doc_dict.get("m_node") or "")
                ok = self.enqueue_delete(
                    did,
                    doc_dict["m_scope"],
                    external_node_id=node_tok,
                )
                if ok:
                    retried_ids.append(did)
                    if node_tok:
                        retried_delete_keys.add((did, node_tok))
            else:
                res = self.enqueue_export(self._build_payload_from_row(doc_dict), force=True)
                if res.sync_status == "PENDING":
                    retried_ids.append(res.doc_id)

        # 补充捞回跨空间迁移或 hard_purge 场景下失败的旧节点 DELETE 队列任务
        for fjob in failed_delete_jobs:
            try:
                fp = json.loads(str(fjob["payload_json"] or "{}"))
            except ValueError:
                continue
            if str(fp.get("action") or "") != "DELETE":
                continue
            f_doc_id = str(fp.get("doc_id") or "")
            f_space = str(fp.get("target_space_id") or "").strip()
            f_node = str(fp.get("target_node_token") or "").strip()
            f_scope = fp.get("visibility_scope") or "PUBLIC_GROUP"
            if not f_doc_id or not f_space or not f_node:
                continue
            if doc_filter_set is not None and f_doc_id not in doc_filter_set:
                continue
            if (f_doc_id, f_node) in retried_delete_keys:
                continue
            retried_delete_keys.add((f_doc_id, f_node))
            self._enqueue_job(
                {
                    "action": "DELETE",
                    "doc_id": f_doc_id,
                    "visibility_scope": f_scope,
                    "target_space_id": f_space,
                    "target_node_token": f_node,
                }
            )
            if f_doc_id not in retried_ids:
                retried_ids.append(f_doc_id)

        return {"retried_count": len(retried_ids), "doc_ids": retried_ids}

    # ------------------------------------------------------------------
    # 异步 Worker 执行与测试期可控等待
    # ------------------------------------------------------------------

    async def _execute_upsert(self, job_payload: dict[str, Any]) -> str | None:
        doc_id = str(job_payload["doc_id"])
        scope: VisibilityScope = job_payload["visibility_scope"]
        target_space_id = str(job_payload["target_space_id"])

        # 防竞态核心校验：进入真正推流前核对实时数据库与开关状态，杜绝已删/回收/迁移/关停文档建出飞书孤儿节点
        if not self.is_runtime_enabled():
            return "飞书同步总开关已暂停，自动取消陈旧队列任务"
        with self.core_db.session() as session:
            live_doc = session.execute(
                text(
                    "SELECT id, visibility_scope, status, sync_external_enabled "
                    "FROM kb_documents WHERE id = :id"
                ),
                {"id": doc_id},
            ).mappings().first()
        if live_doc is None:
            return "本地文档已彻底清除，中止陈旧飞书推送"
        if str(live_doc["status"]) == "RECYCLE_BIN":
            return "本地文档已移入回收站，中止陈旧飞书推送"
        if not bool(live_doc["sync_external_enabled"]):
            return "单条外推开关已关闭，中止陈旧飞书推送"
        if str(live_doc["visibility_scope"]) != scope:
            return "文档密级已迁移，中止旧轨道飞书推送"

        snap = dict(job_payload["doc_snapshot"])
        exp_payload = ExportDocumentPayload(
            doc_id=doc_id,
            visibility_scope=scope,
            doc_kind=str(snap["doc_kind"]),
            title=str(snap["title"]),
            content_md=str(snap["content_md"]),
            topic_name=str(snap["topic_name"]),
            tags=list(snap.get("tags") or []),
            maturity_status=str(snap["maturity_status"]),
            proposer_name=str(snap.get("proposer_name") or "匿名成员"),
            source_raw_msg_ids=list(snap.get("source_raw_msg_ids") or []),
            source_att_ids=list(snap.get("source_att_ids") or []),
            dynamic_metadata=dict(snap.get("dynamic_metadata") or {}),
            sync_external_enabled=bool(snap.get("sync_external_enabled", True)),
            phase=str(snap["phase"]),
            status=str(snap["status"]),
            created_at=str(snap["created_at"]),
            updated_at=str(snap["updated_at"]),
            parent_doc_id=snap.get("parent_doc_id"),
        )
        dep_reason = str(job_payload.get("deprecated_reason") or "")
        superseded_by = (
            str(job_payload["superseded_by_doc_id"])
            if job_payload.get("superseded_by_doc_id")
            else None
        )
        node_title = FeishuDocxRenderer.build_node_title(exp_payload.title, status=exp_payload.status)

        # 读取已有节点映射，判断原地更新 vs 跨空间迁移/远端被误删重建
        mapping = self._get_mapping(doc_id)
        node_token = ""
        obj_token = ""
        if (
            mapping
            and mapping.get("external_space_id") == target_space_id
            and mapping.get("external_node_id")
        ):
            candidate_token = str(mapping["external_node_id"])
            try:
                node_info = await self.client.get_wiki_node(candidate_token)
                if str(node_info.get("space_id") or target_space_id) == target_space_id:
                    node_token = str(node_info.get("node_token") or candidate_token)
                    obj_token = str(node_info.get("obj_token") or "")
            except FeishuApiError as exc:
                if not exc.is_not_found:
                    raise

        if not node_token or not obj_token:
            created = await self.client.create_wiki_node(target_space_id, node_title)
            node_token = str(created.get("node_token") or "")
            obj_token = str(created.get("obj_token") or "")
            if not node_token or not obj_token:
                raise FeishuApiError("飞书创建 Wiki 节点缺少 node_token 或 obj_token")
            # 创建节点成功后立刻落库 node_token，避免后续写块限流重试时重复建新节点
            self._upsert_mapping(
                doc_id=doc_id,
                scope=scope,
                space_id=target_space_id,
                node_id=node_token,
                sync_status="PENDING",
                content_hash="",
                last_error=None,
            )
        else:
            await self.client.update_wiki_title(target_space_id, node_token, node_title)

        blocks = FeishuDocxRenderer.render_blocks(
            exp_payload,
            deprecated_reason=dep_reason,
            superseded_by_doc_id=superseded_by,
        )

        # 处理关联附件：符合大小限额直接上传绑定至 Docx；超限或异常自动降级为元数据说明卡片
        degraded_att_blocks: list[dict[str, Any]] = []
        upload_jobs: list[tuple[str, bytes, bool]] = []
        if exp_payload.source_att_ids:
            max_bytes = max(1, int(self.settings.feishu_max_attachment_mb)) * 1024 * 1024
            ph = ",".join(f":a_{i}" for i in range(len(exp_payload.source_att_ids)))
            params = {f"a_{i}": aid for i, aid in enumerate(exp_payload.source_att_ids)}
            with self.core_db.session() as session:
                att_rows = session.execute(
                    text(
                        f"SELECT id, attachment_type, original_filename, file_size_bytes, "
                        f"sha256_hash, download_status, local_rel_path "
                        f"FROM raw_attachments WHERE id IN ({ph})"
                    ),
                    params,
                ).mappings().all()

            raw_root = self.settings.raw_attachments_dir.resolve()
            for r in att_rows:
                fname = str(r["original_filename"] or f"{r['id']}.bin")
                fsize = int(r["file_size_bytes"] or 0)
                sha_short = str(r["sha256_hash"] or "unknown")[:16]
                rel = str(r["local_rel_path"] or "").strip().replace("\\", "/")
                d_stat = str(r["download_status"] or "")
                reason = ""
                file_bytes: bytes | None = None

                if d_stat == "SKIPPED_TOO_LARGE":
                    reason = f"原始体积 {round(fsize / (1024 * 1024), 2)}MB 超出全局采集上限未落盘"
                elif not rel:
                    reason = f"本地附件未就绪 ({d_stat})"
                else:
                    src = (raw_root / rel).resolve()
                    if raw_root not in src.parents or not src.is_file():
                        reason = "本地附件文件不存在"
                    else:
                        actual_size = src.stat().st_size
                        if actual_size > max_bytes:
                            reason = (
                                f"文件体积 {round(actual_size / (1024 * 1024), 2)}MB "
                                f"超过飞书上传上限 {self.settings.feishu_max_attachment_mb}MB"
                            )
                        else:
                            file_bytes = await asyncio.to_thread(src.read_bytes)

                if reason or file_bytes is None:
                    degraded_att_blocks.append(
                        _text_block(
                            15,
                            "quote",
                            [
                                {
                                    "text_run": {
                                        "content": (
                                            f"[附件元数据说明（已自动降级：{reason}）] "
                                            f"文件名：{fname} | 大小：{round(fsize / (1024 * 1024), 2)}MB | "
                                            f"SHA256：{sha_short} | 请于大肥鱼 Web 后台查看原件"
                                        )
                                    }
                                }
                            ],
                        )
                    )
                else:
                    is_img = Path(fname).suffix.lower() in _IMAGE_EXTS or str(r["attachment_type"]) == "IMAGE"
                    upload_jobs.append((fname, file_bytes, is_img))

        if degraded_att_blocks or upload_jobs:
            blocks.append(
                _text_block(4, "heading2", [{"text_run": {"content": "关联附件"}}])
            )
            blocks.extend(degraded_att_blocks)

        await self.client.replace_docx_content(obj_token, blocks)

        for fname, raw_bytes, is_img in upload_jobs:
            try:
                await self.client.append_attachment_to_docx(
                    obj_token, filename=fname, file_bytes=raw_bytes, is_image=is_img
                )
            except FeishuRateLimitError:
                raise
            except (FeishuApiError, OSError) as exc:
                safe_err = sanitize_feishu_error(str(exc), self.settings.feishu_app_secret)
                await self.client.append_blocks(
                    obj_token,
                    [
                        _text_block(
                            15,
                            "quote",
                            [
                                {
                                    "text_run": {
                                        "content": (
                                            f"[附件元数据说明（飞书媒体上传降级：{safe_err}）] "
                                            f"文件名：{fname} | 请于大肥鱼 Web 后台查看原件"
                                        )
                                    }
                                }
                            ],
                        ),
                    ],
                )

        self._upsert_mapping(
            doc_id=doc_id,
            scope=scope,
            space_id=target_space_id,
            node_id=node_token,
            sync_status="SYNCED",
            content_hash=str(job_payload.get("content_hash") or ""),
            last_error=None,
            retry_count=0,
        )
        return None

    async def _execute_delete(self, job_payload: dict[str, Any]) -> None:
        doc_id = str(job_payload["doc_id"])
        scope: VisibilityScope = job_payload["visibility_scope"]
        target_space_id = str(job_payload["target_space_id"])
        target_node_token = str(job_payload["target_node_token"])

        await self.client.delete_wiki_node(target_space_id, target_node_token)

        # 若文档已被 hard_purge 级联删除，external_sync_mappings 和 kb_documents 行均已不存在，不可再回写 FK 行
        with self.core_db.session() as session:
            doc_exists = session.execute(
                text("SELECT 1 FROM kb_documents WHERE id = :id"), {"id": doc_id}
            ).first()
            mapping_row = session.execute(
                text(
                    "SELECT id, external_node_id FROM external_sync_mappings "
                    "WHERE doc_id = :doc_id AND adapter_name = :adapter"
                ),
                {"doc_id": doc_id, "adapter": self.adapter_name},
            ).mappings().first()

        if doc_exists and mapping_row and str(mapping_row["external_node_id"] or "") == target_node_token:
            self._upsert_mapping(
                doc_id=doc_id,
                scope=scope,
                space_id=target_space_id,
                node_id="",
                sync_status="DELETED",
                content_hash="",
                last_error=None,
                retry_count=0,
            )

    async def _process_one_job(self, job_row: dict[str, Any]) -> None:
        job_id = str(job_row["id"])
        attempts = int(job_row["attempts"] or 0) + 1
        max_attempts = int(job_row["max_attempts"] or 3)
        try:
            payload = json.loads(str(job_row["payload_json"] or "{}"))
        except ValueError:
            payload = {}

        doc_id = str(payload.get("doc_id") or "")
        action = str(payload.get("action") or "UPSERT")
        now_iso = now_cst_iso()

        with self.core_db.session() as session:
            res = session.execute(
                text(
                    "UPDATE async_jobs SET status = 'RUNNING', attempts = :att, updated_at = :ts "
                    "WHERE id = :id AND status = 'QUEUED'"
                ),
                {"att": attempts, "ts": now_iso, "id": job_id},
            )
            if int(res.rowcount or 0) == 0:
                return

        async with self._lock_for_doc(doc_id or job_id):
            cancel_reason: str | None = None
            try:
                if action == "DELETE":
                    await self._execute_delete(payload)
                else:
                    cancel_reason = await self._execute_upsert(payload)
            except Exception as exc:  # noqa: BLE001
                safe_err = sanitize_feishu_error(str(exc), self.settings.feishu_app_secret)
                err_now = now_cst_iso()
                should_retry = attempts < max_attempts
                delay_sec = self.retry_delays[min(attempts - 1, len(self.retry_delays) - 1)]
                if isinstance(exc, FeishuRateLimitError):
                    delay_sec = max(delay_sec, float(exc.retry_after_sec))
                next_run = (now_cst() + timedelta(seconds=delay_sec)).isoformat(
                    timespec="milliseconds"
                )

                with self.core_db.session() as session:
                    session.execute(
                        text(
                            "UPDATE async_jobs "
                            "SET status = :st, next_run_at = :nr, error_message = :err, updated_at = :ts "
                            "WHERE id = :id"
                        ),
                        {
                            "st": "QUEUED" if should_retry else "FAILED",
                            "nr": next_run if should_retry else None,
                            "err": safe_err,
                            "ts": err_now,
                            "id": job_id,
                        },
                    )
                    if doc_id:
                        doc_exists = session.execute(
                            text("SELECT 1 FROM kb_documents WHERE id = :id"), {"id": doc_id}
                        ).first()
                        if doc_exists:
                            if action == "DELETE":
                                session.execute(
                                    text(
                                        "UPDATE external_sync_mappings "
                                        "SET sync_status = :mst, last_error = :err, retry_count = :rc, updated_at = :ts "
                                        "WHERE doc_id = :doc_id AND adapter_name = :adapter "
                                        "AND external_space_id = :space_id AND external_node_id = :node_id"
                                    ),
                                    {
                                        "mst": "PENDING" if should_retry else "FAILED",
                                        "err": safe_err,
                                        "rc": attempts,
                                        "ts": err_now,
                                        "doc_id": doc_id,
                                        "adapter": self.adapter_name,
                                        "space_id": str(payload.get("target_space_id") or ""),
                                        "node_id": str(payload.get("target_node_token") or ""),
                                    },
                                )
                            else:
                                session.execute(
                                    text(
                                        "UPDATE external_sync_mappings "
                                        "SET sync_status = :mst, last_error = :err, retry_count = :rc, updated_at = :ts "
                                        "WHERE doc_id = :doc_id AND adapter_name = :adapter"
                                    ),
                                    {
                                        "mst": "PENDING" if should_retry else "FAILED",
                                        "err": safe_err,
                                        "rc": attempts,
                                        "ts": err_now,
                                        "doc_id": doc_id,
                                        "adapter": self.adapter_name,
                                    },
                                )
                return

            done_now = now_cst_iso()
            with self.core_db.session() as session:
                if cancel_reason:
                    session.execute(
                        text(
                            "UPDATE async_jobs SET status = 'CANCELLED', progress_pct = 0, "
                            "error_message = :reason, updated_at = :ts WHERE id = :id"
                        ),
                        {"reason": cancel_reason, "ts": done_now, "id": job_id},
                    )
                else:
                    session.execute(
                        text(
                            "UPDATE async_jobs SET status = 'SUCCEEDED', progress_pct = 100, "
                            "error_message = NULL, updated_at = :ts WHERE id = :id"
                        ),
                        {"ts": done_now, "id": job_id},
                    )

    def _fetch_due_jobs(self, *, ignore_next_run: bool = False) -> list[dict[str, Any]]:
        now_iso = now_cst_iso()
        due_sql = "" if ignore_next_run else "AND (next_run_at IS NULL OR next_run_at <= :now_iso)"
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT * FROM async_jobs
                    WHERE job_type = 'EXPORT_SYNC'
                      AND status = 'QUEUED'
                      {due_sql}
                    ORDER BY created_at ASC
                    LIMIT 20
                    """
                ),
                {"now_iso": now_iso},
            ).mappings().all()
        return [dict(r) for r in rows]

    async def process_due_once(self, *, ignore_next_run: bool = False) -> int:
        processed = 0
        while not self._stopping:
            due = self._fetch_due_jobs(ignore_next_run=ignore_next_run)
            if not due:
                break
            self._in_flight_count += 1
            self._idle_cond.clear()
            try:
                for job in due:
                    if self._stopping:
                        break
                    await self._process_one_job(job)
                    processed += 1
            finally:
                self._in_flight_count = max(0, self._in_flight_count - 1)
                self._refresh_idle_state()
        return processed

    def _refresh_idle_state(self) -> None:
        with self.core_db.session() as session:
            active_cnt = session.execute(
                text(
                    "SELECT COUNT(*) FROM async_jobs "
                    "WHERE job_type = 'EXPORT_SYNC' AND status IN ('QUEUED', 'RUNNING')"
                )
            ).scalar_one()
        if int(active_cnt or 0) == 0 and self._in_flight_count == 0:
            self._idle_cond.set()
        else:
            self._idle_cond.clear()

    async def _worker_loop(self) -> None:
        while not self._stopping:
            if self._wake_event is not None:
                self._wake_event.clear()
            try:
                await self.process_due_once(ignore_next_run=False)
            except Exception as exc:  # noqa: BLE001
                logger.warning("飞书异步同步 Worker 执行异常: %s", exc)
            self._refresh_idle_state()
            if self._stopping:
                break
            wait_sec = 30.0
            with self.core_db.session() as session:
                due_row = session.execute(
                    text(
                        "SELECT next_run_at FROM async_jobs "
                        "WHERE job_type = 'EXPORT_SYNC' AND status = 'QUEUED' "
                        "ORDER BY CASE WHEN next_run_at IS NULL THEN 0 ELSE 1 END, next_run_at ASC "
                        "LIMIT 1"
                    )
                ).first()
            if due_row is not None:
                next_due = due_row[0]
                if not next_due:
                    wait_sec = 0.05
                else:
                    try:
                        dt_due = now_cst().fromisoformat(str(next_due))
                        delta = (dt_due - now_cst()).total_seconds()
                        wait_sec = max(0.05, min(30.0, delta))
                    except ValueError:
                        wait_sec = 1.0
            if self._wake_event is not None:
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=wait_sec)
                except TimeoutError:
                    continue
            else:
                await asyncio.sleep(wait_sec)

    async def wait_until_idle(
        self, *, timeout: float = 5.0, ignore_backoff: bool = False
    ) -> None:
        """供测试或人工补推后确定性等待当前排队同步消费完成（支持跨线程/跨事件循环）。"""
        loop = self._main_loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if ignore_backoff:
            if loop is not None and not loop.is_closed() and loop is not running:
                fut = asyncio.run_coroutine_threadsafe(
                    self.process_due_once(ignore_next_run=True), loop
                )
                await asyncio.wait_for(asyncio.wrap_future(fut), timeout=timeout)
                return
            await asyncio.wait_for(self.process_due_once(ignore_next_run=True), timeout=timeout)
            return

        self._refresh_idle_state()
        self._notify_worker()
        if not self._idle_cond.is_set():
            ok = await asyncio.to_thread(self._idle_cond.wait, timeout)
            if not ok:
                raise TimeoutError("等待飞书异步同步队列清空超时")

    async def drain(self) -> None:
        self._stopping = True
        if self._wake_event is not None:
            self._wake_event.set()
        task = self._worker_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


class FeishuWikiAdapter(ExportAdapter):
    """实现 ExportAdapter 同步契约的飞书双 Wiki 零阻塞适配器（内部委托异步队列）。"""

    adapter_name = "feishu_wiki"

    def __init__(self, sync_service: FeishuWikiSyncService) -> None:
        self.sync_service = sync_service

    def export_document(self, payload: ExportDocumentPayload) -> ExportResult:
        return self.sync_service.enqueue_export(payload, force=False)

    def delete_document(
        self,
        doc_id: str,
        visibility_scope: VisibilityScope,
        external_node_id: str = "",
    ) -> bool:
        return self.sync_service.enqueue_delete(
            doc_id, visibility_scope, external_node_id=external_node_id
        )

    def health_check(self) -> dict[str, Any]:
        return self.sync_service.get_status_summary()
