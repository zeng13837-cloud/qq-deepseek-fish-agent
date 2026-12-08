"""Phase 11 GitHub 开源项目推荐 MD 零遗漏引擎与兵器库 REST API（/api/v1/arsenal/*）。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.db.vectors import VisibilityScope
from app.gateway.auth import require_admin
from app.gateway.finops_breaker import BudgetTrippedError, ProviderUnavailableError
from app.pipeline.contracts import (
    ChunkConfig,
    EmbeddingDimensionMismatchError,
    IsolationViolationError,
)
from app.services.arsenal import ArsenalService

arsenal_router = APIRouter(prefix="/api/v1/arsenal")


class ArsenalPreviewRequest(BaseModel):
    """0-Token GitHub MD 双层交叉计数预览请求。"""

    md_text: str = Field(..., min_length=1, max_length=500_000)


class ArsenalImportFromTextRequest(BaseModel):
    """从 Web 文本/粘贴 Markdown 创建零遗漏分批建档任务。"""

    md_text: str = Field(..., min_length=1, max_length=500_000)
    default_visibility_scope: VisibilityScope = "PRIVATE_OWNER"
    batch_size: int = Field(default=5, ge=1, le=20)
    use_llm: bool = False
    fallback_zero_token_on_error: bool = False


class ArsenalImportFromAttachmentRequest(BaseModel):
    """从已入库附件（Web 上传或 QQ 群/私聊 .md）一键拉起零遗漏建档任务。"""

    default_visibility_scope: VisibilityScope | None = None
    batch_size: int = Field(default=5, ge=1, le=20)
    use_llm: bool = False
    fallback_zero_token_on_error: bool = False


class ArsenalJobItemOverride(BaseModel):
    """核对页单条微调（补链 / 单条切换密级 / 同源私密批注 / 状态评级）。"""

    index: int = Field(..., ge=0)
    visibility_scope: VisibilityScope | None = None
    private_note_md: str | None = Field(default=None, max_length=50_000)
    repo_url: str | None = Field(default=None, max_length=500)
    follow_status: Literal["#待调研", "#已试用", "#备选方案", "#已淘汰"] | None = None
    value_rating: Literal["HIGH", "MEDIUM", "LOW"] | None = None


class ArsenalJobOptionsUpdateRequest(BaseModel):
    """显眼公开/私密切换开关与单条微调请求。"""

    default_visibility_scope: VisibilityScope | None = None
    use_llm: bool | None = None
    item_overrides: list[ArsenalJobItemOverride] = Field(default_factory=list)


class ArsenalJobRunRequest(BaseModel):
    """分批执行或断点续传请求。"""

    max_batches: int | None = Field(default=None, ge=1, le=100)
    use_llm: bool | None = None
    fallback_zero_token_on_error: bool | None = None


class ArsenalRepoUpdateRequest(BaseModel):
    """兵器库项目卡片元数据与同源私密批注更新。"""

    follow_status: Literal["#待调研", "#已试用", "#备选方案", "#已淘汰"] | None = None
    value_rating: Literal["HIGH", "MEDIUM", "LOW"] | None = None
    repo_url: str | None = Field(default=None, max_length=500)
    core_purpose: str | None = Field(default=None, max_length=2000)
    use_cases: list[str] | None = None
    tech_stack: list[str] | None = None
    private_note_md: str | None = Field(default=None, max_length=50_000)


@arsenal_router.post("/import/preview", summary="0-Token 双层交叉计数预检 GitHub 开源清单")
def preview_github_md(
    body: ArsenalPreviewRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    return svc.preview_markdown(body.md_text)


@arsenal_router.post("/import/from-text", summary="从 Markdown 文本创建零遗漏分批建档任务")
def create_import_from_text(
    body: ArsenalImportFromTextRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    try:
        return svc.create_import_job(
            md_text=body.md_text,
            default_visibility_scope=body.default_visibility_scope,
            source_channel="WEB_PASTE",
            batch_size=body.batch_size,
            use_llm=body.use_llm,
            fallback_zero_token_on_error=body.fallback_zero_token_on_error,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@arsenal_router.post(
    "/import/from-attachment/{att_id}",
    summary="从已落盘 .md 附件创建零遗漏分批建档任务",
)
def create_import_from_attachment(
    att_id: str,
    body: ArsenalImportFromAttachmentRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    try:
        return svc.create_import_job_from_attachment(
            att_id,
            default_visibility_scope=body.default_visibility_scope,
            batch_size=body.batch_size,
            use_llm=body.use_llm,
            fallback_zero_token_on_error=body.fallback_zero_token_on_error,
        )
    except ValueError as exc:
        msg = str(exc)
        code = status.HTTP_404_NOT_FOUND if "未找到" in msg else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=msg) from exc


@arsenal_router.get("/jobs/{job_id}", summary="获取导入核对页覆盖率红绿灯与条目状态")
def get_arsenal_job(
    job_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    try:
        return svc.get_import_job(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@arsenal_router.patch("/jobs/{job_id}/options", summary="切换默认公开/私密开关或微调单条补链")
def update_arsenal_job_options(
    job_id: str,
    body: ArsenalJobOptionsUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    try:
        return svc.update_job_options(
            job_id,
            default_visibility_scope=body.default_visibility_scope,
            use_llm=body.use_llm,
            item_overrides=[ov.model_dump() for ov in body.item_overrides],
        )
    except ValueError as exc:
        msg = str(exc)
        code = status.HTTP_404_NOT_FOUND if "未找到" in msg else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=msg) from exc


@arsenal_router.post("/jobs/{job_id}/run", summary="分批执行或断点续传建档任务")
async def run_arsenal_job(
    job_id: str,
    body: ArsenalJobRunRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    try:
        return await svc.run_import_job(
            job_id,
            max_batches=body.max_batches,
            use_llm=body.use_llm,
            fallback_zero_token_on_error=body.fallback_zero_token_on_error,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@arsenal_router.get("/repos", summary="查询开源项目兵器库卡片列表")
def list_arsenal_repos(
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
    visibility_scope: str | None = Query(default=None),
    follow_status: str | None = Query(default=None),
    tech_stack: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    return svc.list_repos(
        visibility_scope=visibility_scope,
        follow_status=follow_status,
        tech_stack=tech_stack,
        q=q,
        limit=limit,
        offset=offset,
    )


@arsenal_router.patch("/repos/{doc_id}", summary="更新兵器库项目属性或同源私密批注")
def update_arsenal_repo(
    doc_id: str,
    body: ArsenalRepoUpdateRequest,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    try:
        return svc.update_repo(doc_id, **body.model_dump())
    except IsolationViolationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        msg = str(exc)
        code = status.HTTP_404_NOT_FOUND if "未找到" in msg else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=msg) from exc


@arsenal_router.post("/repos/{doc_id}/publish", summary="定稿发布并向量化导出单个开源项目卡片")
async def publish_arsenal_repo(
    doc_id: str,
    request: Request,
    _admin: Annotated[str, Depends(require_admin)],
) -> dict[str, Any]:
    svc: ArsenalService = request.app.state.arsenal
    try:
        return await svc.isolation.publish_document(doc_id, chunk_config=ChunkConfig())
    except BudgetTrippedError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except EmbeddingDimensionMismatchError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
