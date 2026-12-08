"""Web 后台单管理员 JWT 登录鉴权模块。"""

from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, is_placeholder_or_empty

_JWT_ALGORITHM = "HS256"
_bearer_scheme = HTTPBearer(auto_error=False)


def _constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def verify_admin_credentials(username: str, password: str, settings: Settings) -> bool:
    """校验管理员账号密码；未配置强密码或仍为模板占位符时一律拒绝登录。"""
    if is_placeholder_or_empty(settings.web_admin_password):
        return False
    if is_placeholder_or_empty(settings.web_admin_username):
        return False
    user_ok = _constant_time_equals(username, settings.web_admin_username)
    pass_ok = _constant_time_equals(password, settings.web_admin_password)
    return user_ok and pass_ok


def create_access_token(subject: str, settings: Settings) -> tuple[str, int]:
    """签发带过期时间的 HS256 JWT 访问令牌，返回 (token, expires_in_seconds)。"""
    expires_seconds = max(60, int(settings.jwt_expire_minutes) * 60)
    now = datetime.now(UTC)
    payload = {
        "sub": subject,
        "iat": now,
        "exp": now + timedelta(seconds=expires_seconds),
    }
    token = jwt.encode(payload, settings.effective_jwt_secret, algorithm=_JWT_ALGORITHM)
    return token, expires_seconds


def decode_access_token(token: str, settings: Settings) -> str:
    """解析并验证 JWT 令牌，失败抛出 401。"""
    try:
        payload = jwt.decode(
            token,
            settings.effective_jwt_secret,
            algorithms=[_JWT_ALGORITHM],
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="访问令牌无效或已过期",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    subject = payload.get("sub")
    if not subject or not isinstance(subject, str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="访问令牌缺少主体标识",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return subject


def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
) -> str:
    """FastAPI 路由依赖：强制要求携带有效管理员 Bearer Token。"""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未提供管理员认证凭据",
            headers={"WWW-Authenticate": "Bearer"},
        )
    settings: Settings = request.app.state.settings
    return decode_access_token(credentials.credentials, settings)
