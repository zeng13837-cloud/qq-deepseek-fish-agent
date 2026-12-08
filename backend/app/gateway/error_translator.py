"""V2.0 全局异常中文转译与防裸英文堆栈门禁（严禁向前端暴露原始 Traceback 或密钥）。"""

from __future__ import annotations

import logging
import re
import sqlite3

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

_SECRET_PATTERNS = re.compile(
    r"(?i)(sk-[A-Za-z0-9_-]{6,}|zp-[A-Za-z0-9_-]{6,}|Bearer\s+[A-Za-z0-9._-]+|p_skey=[^;\s]+|skey=[^;\s]+)"
)
_PATH_PATTERN = re.compile(r"(?:[A-Za-z]:\\[^\s\"']+|/(?:app|home|tmp|var|usr)/[^\s\"']+)")
_TRACEBACK_HINT = re.compile(r"(?:Traceback \(most recent call last\)|File \"[^\"]+\", line \d+)", re.IGNORECASE)


def sanitize_message_text(raw: str) -> str:
    """脱敏去除路径、密钥、Token，并拦截任何裸英文堆栈片段。"""
    text_val = str(raw or "").strip()
    if not text_val:
        return ""
    text_val = _SECRET_PATTERNS.sub("***", text_val)
    text_val = _PATH_PATTERN.sub("[受保护路径]", text_val)
    if _TRACEBACK_HINT.search(text_val):
        return "后端服务处理时遇到内部异常，已自动脱敏拦截，请查看脱敏排障诊断包或后端日志。"
    return text_val


def translate_exception_zh(exc: BaseException) -> dict[str, str]:
    """将任意未捕获异常转译为中文错误描述与可操作修复建议。"""
    raw_msg = str(exc or "")
    lower = raw_msg.lower()

    if isinstance(exc, (sqlite3.OperationalError, SQLAlchemyError)) or "database is locked" in lower:
        return {
            "error_code": "DB_BUSY_OR_SQL_ERROR",
            "detail": "数据库正忙或写入校验未通过，请稍候 2 秒后重试。",
            "remediation": "如持续出现，可在工作区控制面板检查 dafeiyu-app 健康状态或执行备份校验。",
        }
    if isinstance(exc, TimeoutError) or "timeout" in lower or "timed out" in lower:
        return {
            "error_code": "UPSTREAM_TIMEOUT",
            "detail": "外部接口或模型服务响应超时，本次操作已安全中止。",
            "remediation": "请核查网络连接、代理设置或切换为本地 Ollama 模型后重试。",
        }
    if isinstance(exc, PermissionError):
        return {
            "error_code": "PERMISSION_DENIED",
            "detail": sanitize_message_text(raw_msg) or "权限不足，当前操作已被安全策略拦截。",
            "remediation": "请确认管理员登录态或主人 QQ 身份后重试。",
        }
    if isinstance(exc, ValueError):
        return {
            "error_code": "INVALID_PARAMETER",
            "detail": sanitize_message_text(raw_msg) or "请求参数格式不符合要求，请核对输入内容。",
            "remediation": "请检查必填项、长度限制或枚举选项是否填写正确。",
        }
    if isinstance(exc, OSError):
        return {
            "error_code": "IO_OR_NETWORK_ERROR",
            "detail": "本地文件读写或网络通道暂时不可用，请检查磁盘空间与容器挂载状态。",
            "remediation": "可在工作区控制面板查看 C/D 盘余量及五维健康灯。",
        }
    return {
        "error_code": "INTERNAL_ERROR",
        "detail": "系统处理本次请求时发生异常，已自动拦截原始堆栈以保障安全。",
        "remediation": "请在系统概览执行「全链路自检」，或在控制面板导出脱敏排障包定位。",
    }


def register_global_exception_handlers(app: FastAPI) -> None:
    """为 FastAPI 实例注册统一中文异常拦截器（绝不泄露裸 Traceback）。"""

    @app.exception_handler(StarletteHTTPException)
    async def _http_exc_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        del request
        detail = exc.detail
        if isinstance(detail, str):
            detail = sanitize_message_text(detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail},
            headers=getattr(exc, "headers", None) or None,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exc_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        del request
        fields: list[str] = []
        for err in exc.errors()[:5]:
            loc = ".".join(str(x) for x in err.get("loc", []) if x != "body")
            fields.append(loc or "请求体")
        joined = "、".join(fields) if fields else "请求参数"
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error_code": "VALIDATION_ERROR",
                "detail": f"提交的参数格式有误或缺少必填项（涉及字段：{joined}），请核对后重试。",
                "remediation": "请检查输入框内容、数字范围或必填字段是否完整。",
            },
        )

    @app.exception_handler(Exception)
    async def _unhandled_exc_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("未捕获异常已由中文转译器接管 path=%s", request.url.path)
        translated = translate_exception_zh(exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=translated,
        )
