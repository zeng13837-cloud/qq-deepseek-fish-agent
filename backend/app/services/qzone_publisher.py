"""QQ 空间图文说说发送引擎、三档权限/自由度控制器与隐私防泄密守卫。

安全与架构铁律：
1. 严格物理隔离：绝不导入或检索 PrivateVectorStore，正文强制经过出口隐私与密钥脱敏；
2. 严守风控边界：绝不尝试绕过滑块/验证码，遇登录态失效或风控自动停驻 FALLBACK_MANUAL 供人工补发；
3. 防重幂等门禁：所有发布与确认均持单条 asyncio.Lock + SQL 条件抢占，杜绝重复发送说说。
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import mimetypes
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotAPIError, OneBotV11Adapter, normalize_onebot_segments
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.gateway.finops_breaker import BudgetTrippedError, FinOpsGateway, ProviderUnavailableError
from app.gateway.sanitizer import sanitize_group_response
from app.memory.core_memory import CoreMemoryService
from app.pipeline.text_utils import now_cst
from app.services.account_shield import AccountShieldService, read_global_pref, write_global_pref

logger = logging.getLogger(__name__)

QZoneFreedomMode = Literal["DISABLED", "CONFIRM_REQUIRED", "OWNER_DIRECT_ALLOWED"]
QZoneVisibilityMode = Literal["SELF_ONLY", "FRIENDS_ALL"]

_VALID_FREEDOM_MODES = frozenset({"DISABLED", "CONFIRM_REQUIRED", "OWNER_DIRECT_ALLOWED"})
_VALID_VISIBILITY_MODES = frozenset({"SELF_ONLY", "FRIENDS_ALL"})
_MAX_QZONE_IMAGES = 9
_CONFIRM_TTL_MINUTES = 5
_JSONP_RE = re.compile(r"^[a-zA-Z0-9_$.]+\((.*)\);?\s*$", re.DOTALL)
_TOKEN_LEAK_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|zp-[A-Za-z0-9_-]{8,}|p_skey=[^\s;]+|skey=[^\s;]+)"
)


class QZoneError(RuntimeError):
    """QQ 空间说说业务与接口调用基础异常。"""


class QZonePermissionError(PermissionError):
    """后台权限或自由度档位拦截异常。"""


class QZoneAuthError(QZoneError):
    """NapCat 未连接或未能取得有效的 QQ 空间 Cookie（需人工登录/刷新）。"""


class QZoneRiskControlError(QZoneError):
    """触发 QQ 空间频控/验证码或登录态过期，严禁自动绕过。"""


def compute_qzone_gtk(p_skey: str) -> int:
    """按 QQ 空间 Web 协议标准从 p_skey 计算 g_tk 校验值。"""
    h = 5381
    for ch in p_skey:
        h += (h << 5) + ord(ch)
    return h & 0x7FFFFFFF


def parse_cookie_header(raw_cookies: str) -> dict[str, str]:
    """解析 OneBot get_cookies 返回的 Cookie 字符串。"""
    parsed: dict[str, str] = {}
    for chunk in str(raw_cookies or "").split(";"):
        if "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        clean_k = k.strip()
        if clean_k:
            parsed[clean_k] = v.strip()
    return parsed


def _parse_jsonp_or_json(text_body: str) -> dict[str, Any]:
    raw = str(text_body or "").strip()
    if not raw:
        return {}
    m = _JSONP_RE.match(raw)
    if m:
        raw = m.group(1).strip()
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except ValueError:
        return {}


def _is_safe_remote_image_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        return True


def default_qzone_prefs() -> dict[str, Any]:
    return {
        "freedom_mode": "CONFIRM_REQUIRED",
        "default_visibility": "SELF_ONLY",
        "allow_ai_rewrite": True,
        "daily_post_limit": 3,
        "min_interval_minutes": 10,
        "default_tone_prompt": "简练自然、真诚有温度，如实表达需求要点，绝不捏造事实或暴露隐私。",
    }


class QZoneWebClient:
    """QQ 空间 Web 图文说说协议客户端（支持注入 MockTransport 进行离线测试）。"""

    def __init__(
        self,
        *,
        settings: Settings,
        onebot: OneBotV11Adapter,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.settings = settings
        self.onebot = onebot
        self._has_custom_factory = http_client_factory is not None
        self._http_client_factory = http_client_factory or self._default_client

    def _default_client(self) -> httpx.AsyncClient:
        proxy = self.settings.http_proxy.strip() or None
        return httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=8.0),
            proxy=proxy,
        )

    async def resolve_qzone_auth(self) -> tuple[str, str, int]:
        """向已连接 NapCat 请求 qzone.qq.com Cookie 并提取 uin / Cookie / g_tk。"""
        if not getattr(self.onebot, "connected", False):
            raise QZoneAuthError("NapCatQQ 当前未连接，无法获取 QQ 空间登录态")
        try:
            res = await self.onebot.call_api("get_cookies", {"domain": "qzone.qq.com"}, timeout=10.0)
        except OneBotAPIError as exc:
            raise QZoneAuthError(f"向 NapCat 获取 QQ 空间 Cookie 失败: {exc}") from exc

        raw_cookie = ""
        if isinstance(res, dict):
            raw_cookie = str(res.get("cookies") or res.get("cookie") or "")
        elif isinstance(res, str):
            raw_cookie = res

        jar = parse_cookie_header(raw_cookie)
        p_skey = jar.get("p_skey") or jar.get("skey") or ""
        raw_uin = jar.get("p_uin") or jar.get("uin") or str(
            self.onebot.bot_qq_id or self.settings.bot_qq_account or ""
        )
        uin = re.sub(r"^[oO]0*", "", raw_uin).strip()
        if not uin or not p_skey:
            raise QZoneAuthError("未从 NapCat 获取到有效 p_skey/uin，请检查 QQ 小号是否已完整登录")
        return uin, raw_cookie, compute_qzone_gtk(p_skey)

    async def upload_image(
        self,
        client: httpx.AsyncClient,
        *,
        uin: str,
        cookie_header: str,
        g_tk: int,
        filename: str,
        image_bytes: bytes,
    ) -> dict[str, str]:
        """上传单张图片至 QQ 空间相册临时通道，返回 richval 与 picbo。"""
        b64_img = base64.b64encode(image_bytes).decode("ascii")
        url = f"https://up.qzone.qq.com/cgi-bin/upload/cgi_upload_image?g_tk={g_tk}"
        headers = {
            "Cookie": cookie_header,
            "Origin": "https://user.qzone.qq.com",
            "Referer": f"https://user.qzone.qq.com/{uin}",
        }
        payload = {
            "filename": filename,
            "uin": uin,
            "skey": parse_cookie_header(cookie_header).get("skey", ""),
            "zzpaneluin": uin,
            "p_uin": uin,
            "p_skey": parse_cookie_header(cookie_header).get("p_skey", ""),
            "qzonetoken": "",
            "uploadtype": "1",
            "albumtype": "7",
            "exttype": "0",
            "refer": "shuoshuo",
            "output_type": "json",
            "charset": "utf-8",
            "output_charset": "utf-8",
            "upload_hd": "1",
            "hd_width": "2048",
            "hd_height": "10000",
            "hd_quality": "96",
            "backUrls": "http://upbak.photo.qzone.qq.com/cgi-bin/upload/cgi_upload_image",
            "base64": "1",
            "picfile": b64_img,
        }
        try:
            resp = await client.post(url, headers=headers, data=payload)
        except httpx.HTTPError as exc:
            raise QZoneError(f"上传说说图片网络异常: {exc}") from exc

        body = _parse_jsonp_or_json(resp.text)
        ret = int(body.get("ret", -1)) if body else -1
        if ret in (-3000, -4001, 10002):
            raise QZoneRiskControlError(f"QQ 空间图片上传触发登录失效或风控验证 (ret={ret})")
        if resp.status_code >= 400 or ret != 0:
            raise QZoneError(f"QQ 空间图片上传失败 ret={ret}: {body.get('msg') or resp.status_code}")

        data = body.get("data") if isinstance(body.get("data"), dict) else body
        richval = str(data.get("richval") or "").strip()
        if not richval:
            albumid = str(data.get("albumid") or "")
            lloc = str(data.get("lloc") or "")
            sloc = str(data.get("sloc") or lloc)
            img_type = str(data.get("type") or "1")
            w = str(data.get("width") or 0)
            h = str(data.get("height") or 0)
            if albumid and lloc:
                richval = f",{albumid},{lloc},{sloc},{img_type},{h},{w},,{h},{w}"
        pic_url = str(data.get("url") or "")
        picbo = ""
        if "bo=" in pic_url:
            picbo = pic_url.split("bo=", 1)[1].split("&", 1)[0]
        return {"richval": richval, "picbo": picbo or str(data.get("picbo") or ""), "url": pic_url}

    async def publish_shuoshuo(
        self,
        *,
        content_text: str,
        image_files: list[Path],
        visibility_mode: QZoneVisibilityMode,
    ) -> str:
        """发布文字或图文组合 QQ 空间说说，成功返回说说 tid。"""
        uin, cookie_header, g_tk = await self.resolve_qzone_auth()
        headers = {
            "Cookie": cookie_header,
            "Origin": "https://user.qzone.qq.com",
            "Referer": f"https://user.qzone.qq.com/{uin}",
        }
        uploaded: list[dict[str, str]] = []
        async with self._http_client_factory() as client:
            for img_path in image_files[:_MAX_QZONE_IMAGES]:
                raw_bytes = await asyncio.to_thread(img_path.read_bytes)
                info = await self.upload_image(
                    client,
                    uin=uin,
                    cookie_header=cookie_header,
                    g_tk=g_tk,
                    filename=img_path.name,
                    image_bytes=raw_bytes,
                )
                uploaded.append(info)

            form: dict[str, str] = {
                "syn_tweet_verson": "1",
                "paramstr": "1",
                "pic_template": "",
                "con": content_text,
                "feedversion": "1",
                "ver": "1",
                "ugc_right": "64" if visibility_mode == "SELF_ONLY" else "1",
                "hostuin": uin,
                "code_version": "1",
                "format": "fs",
                "qzreferrer": f"https://user.qzone.qq.com/{uin}",
            }
            richvals = [u["richval"] for u in uploaded if u.get("richval")]
            if richvals:
                form["richtype"] = "1"
                form["richval"] = "\t".join(richvals)
                picbos = [u["picbo"] for u in uploaded if u.get("picbo")]
                if picbos:
                    form["pic_bo"] = ",".join(picbos)
                form["subrichtype"] = "1"

            pub_url = (
                "https://user.qzone.qq.com/proxy/domain/taotao.qzone.qq.com/"
                f"cgi-bin/emotion_publish_v6?g_tk={g_tk}"
            )
            try:
                resp = await client.post(pub_url, headers=headers, data=form)
            except httpx.HTTPError as exc:
                raise QZoneError(f"发送 QQ 空间说说网络异常: {exc}") from exc

        body = _parse_jsonp_or_json(resp.text)
        code = int(body.get("code", body.get("ret", -1))) if body else -1
        subcode = int(body.get("subcode", 0)) if body else 0
        if code in (-3000, -4001) or "verify" in str(body.get("message") or "").lower():
            raise QZoneRiskControlError(f"QQ 空间发表触发风控或验证码校验 (code={code})")
        if resp.status_code >= 400 or code != 0 or subcode not in (0,):
            msg = body.get("message") or body.get("msg") or f"HTTP {resp.status_code}"
            raise QZoneError(f"QQ 空间发表说说失败 code={code}: {msg}")

        tid = str(body.get("tid") or (body.get("data") or {}).get("tid") or "").strip()
        return tid or f"qzone_{uuid.uuid4().hex[:10]}"


class QZoneService:
    """QQ 空间图文说说发布编排、三档自由度授权与台账管理器。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        core_memory: CoreMemoryService,
        finops_gateway: FinOpsGateway,
        onebot: OneBotV11Adapter,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        clock: Callable[[], datetime] | None = None,
        account_shield: AccountShieldService | None = None,
        backup_alert: Any | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.core_memory = core_memory
        self.finops = finops_gateway
        self.onebot = onebot
        self._http_client_factory = http_client_factory
        self._clock = clock or now_cst
        self.account_shield = account_shield
        self.backup_alert = backup_alert
        self._post_locks: dict[str, asyncio.Lock] = {}
        self.client = QZoneWebClient(
            settings=settings,
            onebot=onebot,
            http_client_factory=http_client_factory,
        )

    def _lock_for_post(self, post_id: str) -> asyncio.Lock:
        lock = self._post_locks.get(post_id)
        if lock is None:
            lock = asyncio.Lock()
            self._post_locks[post_id] = lock
        return lock

    @property
    def media_root(self) -> Path:
        root = self.settings.data_dir / "qzone_media"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _now(self) -> datetime:
        dt = self._clock()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC).astimezone(now_cst().tzinfo)
        return dt

    def _now_iso(self) -> str:
        return self._now().isoformat(timespec="milliseconds")

    def _today_cst(self) -> str:
        return self._now().strftime("%Y-%m-%d")

    def _read_prefs(self) -> dict[str, Any]:
        prefs = read_global_pref(self.core_db, "_qzone_prefs", default_qzone_prefs)
        if prefs.get("freedom_mode") not in _VALID_FREEDOM_MODES:
            prefs["freedom_mode"] = "CONFIRM_REQUIRED"
        if prefs.get("default_visibility") not in _VALID_VISIBILITY_MODES:
            prefs["default_visibility"] = "SELF_ONLY"
        prefs["allow_ai_rewrite"] = bool(prefs.get("allow_ai_rewrite", True))
        prefs["daily_post_limit"] = max(1, min(20, int(prefs.get("daily_post_limit", 3))))
        prefs["min_interval_minutes"] = max(0, min(1440, int(prefs.get("min_interval_minutes", 10))))
        prefs["default_tone_prompt"] = str(prefs.get("default_tone_prompt") or "")[:300]
        return prefs

    def _runtime_stats(self, prefs: dict[str, Any]) -> dict[str, Any]:
        today_prefix = self._today_cst()
        with self.core_db.session() as session:
            pub_today = int(
                session.execute(
                    text(
                        "SELECT COUNT(*) FROM qzone_posts "
                        "WHERE status = 'PUBLISHED' AND published_at LIKE :day_prefix"
                    ),
                    {"day_prefix": f"{today_prefix}%"},
                ).scalar_one()
                or 0
            )
            last_pub_at = session.execute(
                text(
                    "SELECT published_at FROM qzone_posts "
                    "WHERE status = 'PUBLISHED' AND published_at IS NOT NULL "
                    "ORDER BY published_at DESC LIMIT 1"
                )
            ).scalar_one_or_none()
            pending_cnt = int(
                session.execute(
                    text("SELECT COUNT(*) FROM qzone_posts WHERE status = 'PENDING_CONFIRM'")
                ).scalar_one()
                or 0
            )

        cooldown_left = 0
        min_iv_sec = int(prefs["min_interval_minutes"]) * 60
        if last_pub_at and min_iv_sec > 0:
            try:
                dt_last = datetime.fromisoformat(str(last_pub_at))
                elapsed = (self._now() - dt_last).total_seconds()
                if elapsed < min_iv_sec:
                    cooldown_left = int(min_iv_sec - elapsed)
            except ValueError:
                pass

        return {
            "today_published_count": pub_today,
            "remaining_today": max(0, int(prefs["daily_post_limit"]) - pub_today),
            "cooldown_remaining_sec": cooldown_left,
            "pending_confirm_count": pending_cnt,
            "onebot_connected": bool(getattr(self.onebot, "connected", False)),
        }

    def get_settings(self) -> dict[str, Any]:
        prefs = self._read_prefs()
        return {**prefs, **self._runtime_stats(prefs)}

    def update_settings(
        self,
        *,
        freedom_mode: str | None = None,
        default_visibility: str | None = None,
        allow_ai_rewrite: bool | None = None,
        daily_post_limit: int | None = None,
        min_interval_minutes: int | None = None,
        default_tone_prompt: str | None = None,
    ) -> dict[str, Any]:
        prefs = self._read_prefs()
        if freedom_mode is not None:
            if freedom_mode not in _VALID_FREEDOM_MODES:
                raise ValueError(f"无效自由度模式: {freedom_mode}")
            prefs["freedom_mode"] = freedom_mode
        if default_visibility is not None:
            if default_visibility not in _VALID_VISIBILITY_MODES:
                raise ValueError(f"无效可见范围: {default_visibility}")
            prefs["default_visibility"] = default_visibility
        if allow_ai_rewrite is not None:
            prefs["allow_ai_rewrite"] = bool(allow_ai_rewrite)
        if daily_post_limit is not None:
            prefs["daily_post_limit"] = max(1, min(20, int(daily_post_limit)))
        if min_interval_minutes is not None:
            prefs["min_interval_minutes"] = max(0, min(1440, int(min_interval_minutes)))
        if default_tone_prompt is not None:
            prefs["default_tone_prompt"] = str(default_tone_prompt).strip()[:300]

        write_global_pref(self.core_db, "_qzone_prefs", prefs)
        return self.get_settings()

    def _collect_forbidden_snippets(self) -> list[str]:
        items = self.core_memory.list_memories(visibility_scope="PRIVATE_OWNER", is_enabled=True)[
            "items"
        ]
        snippets: list[str] = []
        for item in items:
            if item.get("category") == "PRIVACY_RULE":
                continue
            content = str(item.get("content") or "").strip()
            if len(content) >= 6:
                snippets.append(content[:80])
        return snippets

    def sanitize_qzone_content(self, raw_text: str) -> str:
        """出口防泄密闸门：拒绝含密钥、系统预算或私密核心记忆片段的说说外发。"""
        cleaned = str(raw_text or "").strip()
        if not cleaned:
            return ""
        for sec in (
            self.settings.feishu_app_secret,
            self.settings.onebot_ws_token,
            self.settings.siliconflow_api_key,
            self.settings.deepseek_api_key,
            self.settings.zhipu_api_key,
            self.settings.backup_llm_api_key,
        ):
            s = str(sec or "").strip()
            if len(s) >= 6 and s in cleaned:
                raise ValueError("说说正文疑似包含系统敏感密钥，已拦截禁止外发")
        if _TOKEN_LEAK_RE.search(cleaned):
            raise ValueError("说说正文包含类似 API Key / QQ Cookie 凭证特征，已拦截禁止外发")

        san = sanitize_group_response(
            cleaned,
            forbidden_snippets=self._collect_forbidden_snippets(),
        )
        if san.was_blocked:
            raise ValueError(
                f"说说正文命中隐私/安全过滤规则（{','.join(san.violations)}），已拦截防泄露"
            )
        return san.safe_text.strip()

    def _next_confirm_code(self) -> str:
        with self.core_db.session() as session:
            active_codes = {
                str(r[0]).upper()
                for r in session.execute(
                    text("SELECT confirm_code FROM qzone_posts WHERE status = 'PENDING_CONFIRM'")
                ).fetchall()
            }
        for i in range(1, 100):
            cand = f"#Q{i:02d}"
            if cand not in active_codes:
                return cand
        return f"#Q{uuid.uuid4().hex[:4].upper()}"

    def store_uploaded_media(self, files: list[tuple[str, bytes]], post_id: str) -> list[str]:
        """校验并安全落盘最多 9 张说说配图至 data/qzone_media/<post_id>/。"""
        if not files:
            return []
        if len(files) > _MAX_QZONE_IMAGES:
            raise ValueError(f"单条 QQ 空间说说最多携带 {_MAX_QZONE_IMAGES} 张图片")
        post_dir = (self.media_root / post_id).resolve()
        if self.media_root.resolve() not in post_dir.parents:
            raise ValueError("非法媒体存储路径")
        post_dir.mkdir(parents=True, exist_ok=True)

        rel_paths: list[str] = []
        max_bytes = self.settings.max_attachment_bytes
        for idx, (orig_name, data) in enumerate(files, start=1):
            if not data:
                continue
            if len(data) > max_bytes:
                raise ValueError(f"图片 {orig_name} 超过单文件大小上限 ({self.settings.max_attachment_mb} MB)")
            ext = Path(orig_name or "img.jpg").suffix.lower()
            if ext not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}:
                ext = ".jpg"
            fname = f"img_{idx:02d}{ext}"
            dst = (post_dir / fname).resolve()
            if post_dir not in dst.parents:
                raise ValueError("非法图片文件名")
            dst.write_bytes(data)
            rel_paths.append(f"{post_id}/{fname}")
        return rel_paths

    async def extract_images_from_private_event(
        self, event: dict[str, Any], post_id: str
    ) -> list[str]:
        """从主人私聊 OneBot 图文消息中提取图片下载并落盘供发布说说。"""
        segments = normalize_onebot_segments(event.get("message"))
        collected: list[tuple[str, bytes]] = []
        for idx, seg in enumerate(segments, start=1):
            if len(collected) >= _MAX_QZONE_IMAGES:
                break
            if str(seg.get("type") or "").strip() != "image":
                continue
            data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
            url = str(data.get("url") or "").strip()
            file_ref = str(data.get("file") or f"qq_img_{idx}.jpg").strip()
            if not url and file_ref and getattr(self.onebot, "connected", False):
                try:
                    img_info = await self.onebot.call_api("get_image", {"file": file_ref}, timeout=6.0)
                    if isinstance(img_info, dict):
                        url = str(img_info.get("url") or "").strip()
                except OneBotAPIError as exc:
                    logger.warning("调用 OneBot get_image 失败 (%s): %s", file_ref, exc)
            if not url:
                continue
            if not self._http_client_factory and not _is_safe_remote_image_url(url):
                logger.warning("拒绝非全局公网图片地址: %s", url)
                continue
            try:
                if self._http_client_factory:
                    async with self._http_client_factory() as cli:
                        resp = await cli.get(url, timeout=15.0)
                else:
                    async with self.client._default_client() as cli:
                        resp = await cli.get(url, timeout=15.0, follow_redirects=True)
                resp.raise_for_status()
                raw = resp.content
                if raw and len(raw) <= self.settings.max_attachment_bytes:
                    collected.append((Path(file_ref).name or f"qq_{idx}.jpg", raw))
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("下载私聊说说配图失败 (%s): %s", url, exc)

        return self.store_uploaded_media(collected, post_id)

    def resolve_media_file(self, post_id: str, filename: str) -> Path | None:
        clean_name = Path(filename).name
        if not clean_name or clean_name != filename:
            return None
        target = (self.media_root / post_id / clean_name).resolve()
        root_resolved = self.media_root.resolve()
        if root_resolved not in target.parents or not target.is_file():
            return None
        return target

    async def _rewrite_with_ai(self, *, prompt: str, image_count: int, tone: str) -> str:
        """按主人需求和设定的口吻润色说说文案（严禁读私密库）。"""
        sys_prompt = (
            "你是大肥鱼主人的 QQ 空间文案助手。请严格遵循主人的核心要求生成一条适合发在 QQ 空间的中文说说：\n"
            f"- 风格要求：{tone}\n"
            "- 字数简明有力（一般 20~240 字），口语自然，不要出现系统架构/密钥/预算/私密批注词汇；\n"
            "- 直接输出最终说说正文，不要附加「好的，这是为您生成的文案：」等解释前后缀。"
        )
        user_msg = f"主人要求：{prompt}\n携带配图数量：{image_count} 张"
        res = await self.finops.call_chat(
            tier="ECONOMY_FREE",
            module_name="QA_CREATION",
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg},
            ],
            temperature=0.6,
            max_tokens=500,
        )
        choices = (res.get("data") or {}).get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            txt = str(msg.get("content") or "").strip()
            if txt:
                return txt[:1500]
        return prompt.strip()

    def _format_post_row(self, row: Any) -> dict[str, Any]:
        item = dict(row)
        try:
            paths = json.loads(str(item.get("media_paths_json") or "[]"))
        except ValueError:
            paths = []
        item["media_paths"] = [str(p) for p in paths if p]
        item["media_filenames"] = [Path(p).name for p in item["media_paths"]]
        item["ai_rewritten"] = bool(item.get("ai_rewritten"))
        return item

    def _expire_stale_pending(self) -> None:
        now_iso = self._now_iso()
        with self.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE qzone_posts SET status = 'EXPIRED', updated_at = :now_iso "
                    "WHERE status = 'PENDING_CONFIRM' AND expires_at IS NOT NULL AND expires_at <= :now_iso"
                ),
                {"now_iso": now_iso},
            )

    async def create_post(
        self,
        *,
        source_channel: Literal["QQ_PRIVATE", "WEB_ADMIN"],
        source_prompt: str,
        uploaded_images: list[tuple[str, bytes]] | None = None,
        private_event: dict[str, Any] | None = None,
        use_ai_rewrite: bool = False,
        visibility_mode: str | None = None,
        request_direct_publish: bool = False,
        material_doc_ids: list[str] | None = None,
        confirm_private_material: bool = False,
    ) -> dict[str, Any]:
        """创建说说草稿或确认单；当处于 OWNER_DIRECT_ALLOWED 且在限额与冷却内可直接发送。"""
        prefs = self._read_prefs()
        freedom: QZoneFreedomMode = prefs["freedom_mode"]
        if freedom == "DISABLED":
            raise QZonePermissionError("后台当前处于「禁止 QQ 空间发布 (DISABLED)」模式，已拦截本次说说请求")

        clean_prompt = str(source_prompt or "").strip()
        vis: QZoneVisibilityMode = (
            visibility_mode  # type: ignore[assignment]
            if visibility_mode in _VALID_VISIBILITY_MODES
            else prefs["default_visibility"]
        )

        post_id = f"qz_{uuid.uuid4().hex[:14]}"
        media_rels: list[str] = []
        if uploaded_images:
            media_rels.extend(self.store_uploaded_media(uploaded_images, post_id))
        if private_event is not None and len(media_rels) < _MAX_QZONE_IMAGES:
            extra_rels = await self.extract_images_from_private_event(private_event, post_id)
            media_rels.extend(extra_rels[: _MAX_QZONE_IMAGES - len(media_rels)])

        if not clean_prompt and not media_rels:
            raise ValueError("说说文字正文与配图不能同时为空")

        if material_doc_ids:
            self._validate_material_privacy(
                material_doc_ids,
                confirm_private_material=confirm_private_material,
            )

        final_text = clean_prompt
        did_ai_rewrite = False
        if use_ai_rewrite:
            if not prefs["allow_ai_rewrite"]:
                raise QZonePermissionError("后台已关闭 AI 代写润色自由度（allow_ai_rewrite=False）")
            try:
                final_text = await self._rewrite_with_ai(
                    prompt=clean_prompt or "给这些图片配一段简洁积极的生活感悟说说",
                    image_count=len(media_rels),
                    tone=str(prefs["default_tone_prompt"]),
                )
                did_ai_rewrite = True
            except (BudgetTrippedError, ProviderUnavailableError) as exc:
                raise QZoneError(f"AI 文案润色受预算或模型状态限制: {exc}") from exc

        safe_text = self.sanitize_qzone_content(final_text)
        now_dt = self._now()
        now_iso = now_dt.isoformat(timespec="milliseconds")
        expires_iso = (now_dt + timedelta(minutes=_CONFIRM_TTL_MINUTES)).isoformat(
            timespec="milliseconds"
        )
        confirm_code = self._next_confirm_code()

        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO qzone_posts (
                        id, agent_id, profile_id, confirm_code, source_channel,
                        source_prompt, content_text, media_paths_json,
                        visibility_mode, freedom_mode, ai_rewritten, status,
                        expires_at, created_at, updated_at
                    ) VALUES (
                        :id, :aid, :pid, :code, :ch,
                        :prompt, :content, :media,
                        :vis, :fmode, :ai, 'PENDING_CONFIRM',
                        :exp, :ts, :ts
                    )
                    """
                ),
                {
                    "id": post_id,
                    "aid": DEFAULT_AGENT_ID,
                    "pid": DEFAULT_PROFILE_ID,
                    "code": confirm_code,
                    "ch": source_channel,
                    "prompt": clean_prompt[:1000],
                    "content": safe_text,
                    "media": json.dumps(media_rels, ensure_ascii=False),
                    "vis": vis,
                    "fmode": freedom,
                    "ai": 1 if did_ai_rewrite else 0,
                    "exp": expires_iso,
                    "ts": now_iso,
                },
            )

        stats = self._runtime_stats(prefs)
        auto_downgrade_reason = ""
        can_direct = (
            freedom == "OWNER_DIRECT_ALLOWED"
            and request_direct_publish
            and stats["remaining_today"] > 0
            and stats["cooldown_remaining_sec"] == 0
        )
        if freedom == "OWNER_DIRECT_ALLOWED" and request_direct_publish and not can_direct:
            if stats["remaining_today"] <= 0:
                auto_downgrade_reason = f"今日自动直发已达上限 ({prefs['daily_post_limit']} 条)，已自动转为确认工单"
            elif stats["cooldown_remaining_sec"] > 0:
                auto_downgrade_reason = (
                    f"距上次发表冷却还剩 {stats['cooldown_remaining_sec']} 秒，已自动转为确认工单"
                )

        if can_direct:
            out = await self._execute_publish(post_id)
            out["auto_downgrade_reason"] = ""
            return out

        post_row = self.get_post(post_id)
        assert post_row is not None
        post_row["auto_downgrade_reason"] = auto_downgrade_reason
        return post_row

    def get_post(self, post_id: str) -> dict[str, Any] | None:
        self._expire_stale_pending()
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM qzone_posts WHERE id = :id"),
                {"id": post_id},
            ).mappings().first()
        return self._format_post_row(row) if row else None

    def _validate_material_privacy(
        self,
        doc_ids: list[str],
        *,
        confirm_private_material: bool,
    ) -> None:
        cleaned = [str(d).strip() for d in doc_ids if str(d).strip()]
        if not cleaned:
            return
        with self.core_db.session() as session:
            placeholders = ",".join(f":d_{i}" for i in range(len(cleaned)))
            params = {f"d_{i}": cid for i, cid in enumerate(cleaned)}
            rows = session.execute(
                text(
                    f"SELECT id, title, visibility_scope, source_att_ids_json "
                    f"FROM kb_documents WHERE id IN ({placeholders})"
                ),
                params,
            ).mappings().all()
        risky_titles: list[str] = []
        for r in rows:
            if str(r["visibility_scope"]) == "PRIVATE_OWNER":
                risky_titles.append(str(r["title"]))
        if risky_titles and not confirm_private_material:
            raise QZonePermissionError(
                f"防误发拦截：所选素材「{'、'.join(risky_titles[:3])}」源自 PRIVATE_OWNER 私密轨道/批注，请勾选红字防误发确认或剔除私密素材后再发布。"
            )

    def list_material_candidates(self, *, limit_per_source: int = 12) -> dict[str, Any]:
        """多源一键选材：聚合公开/私密灵感卡、开源兵器库、A/B 级商业情报与群精华（含防私密提示）。"""
        lim = max(1, min(30, int(limit_per_source)))
        insight_cards: list[dict[str, Any]] = []
        github_repos: list[dict[str, Any]] = []
        ai_biz_cases: list[dict[str, Any]] = []
        group_essences: list[dict[str, Any]] = []

        with self.core_db.session() as session:
            doc_rows = session.execute(
                text(
                    "SELECT id, title, content_md, visibility_scope, doc_kind, topic_name, "
                    "dynamic_metadata_json, source_att_ids_json, updated_at "
                    "FROM kb_documents "
                    "WHERE status = 'PUBLISHED' AND doc_kind != 'PRIVATE_NOTE' "
                    "ORDER BY updated_at DESC LIMIT 120"
                )
            ).mappings().all()

            prop_rows = session.execute(
                text(
                    "SELECT id, group_id, confirm_code, action_type, payload_json, executed_at, created_at "
                    "FROM group_action_proposals "
                    "WHERE status = 'EXECUTED' AND confirm_code LIKE '#T%' "
                    "ORDER BY created_at DESC LIMIT :lim"
                ),
                {"lim": lim},
            ).mappings().all()

        for r in doc_rows:
            try:
                meta = json.loads(str(r["dynamic_metadata_json"] or "{}"))
            except ValueError:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            sub_kind = str(meta.get("sub_kind") or "")
            scope = str(r["visibility_scope"])
            try:
                att_ids = json.loads(str(r["source_att_ids_json"] or "[]"))
            except ValueError:
                att_ids = []
            has_private_risk = (scope == "PRIVATE_OWNER") or bool(scope == "PRIVATE_OWNER" and att_ids)
            entry = {
                "id": str(r["id"]),
                "title": str(r["title"]),
                "excerpt": str(r["content_md"] or "")[:240],
                "visibility_scope": scope,
                "topic_name": str(r["topic_name"] or ""),
                "sub_kind": sub_kind,
                "private_risk_warning": has_private_risk,
                "warning_label": "⚠️ 含私密来源/截图，发说说前须核对脱敏" if has_private_risk else "",
                "updated_at": str(r["updated_at"]),
            }
            if sub_kind == "GITHUB_REPO" and len(github_repos) < lim:
                github_repos.append(entry)
            elif sub_kind == "AI_BIZ_CASE":
                cred = meta.get("credibility") if isinstance(meta.get("credibility"), dict) else {}
                grade = str(cred.get("credibility_grade") or "B").upper()
                if grade in ("A", "B") and not cred.get("exaggerated_flag") and len(ai_biz_cases) < lim:
                    entry["credibility_grade"] = grade
                    ai_biz_cases.append(entry)
            elif r["doc_kind"] == "INSIGHT_CARD" and len(insight_cards) < lim:
                insight_cards.append(entry)

        for p in prop_rows:
            try:
                pl = json.loads(str(p["payload_json"] or "{}"))
            except ValueError:
                pl = {}
            content = str((pl or {}).get("content") or (pl or {}).get("fallback_manual_text") or "").strip()
            if content:
                group_essences.append(
                    {
                        "id": str(p["id"]),
                        "title": f"{p['confirm_code']} 群 {p['group_id']} ({p['action_type']})",
                        "excerpt": content[:240],
                        "visibility_scope": "PUBLIC_GROUP",
                        "private_risk_warning": False,
                        "warning_label": "",
                        "updated_at": str(p["executed_at"] or p["created_at"]),
                    }
                )

        return {
            "insight_cards": insight_cards,
            "github_repos": github_repos,
            "ai_biz_cases": ai_biz_cases,
            "group_essences": group_essences,
        }

    def list_posts(self, *, limit: int = 50, status_filter: str | None = None) -> list[dict[str, Any]]:
        self._expire_stale_pending()
        where_sql = "status = :st" if status_filter else "1=1"
        params: dict[str, Any] = {"lim": max(1, min(limit, 200))}
        if status_filter:
            params["st"] = status_filter
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"SELECT * FROM qzone_posts WHERE {where_sql} "
                    "ORDER BY created_at DESC LIMIT :lim"
                ),
                params,
            ).mappings().all()
        return [self._format_post_row(r) for r in rows]

    def _resolve_post_id(self, id_or_code: str) -> str:
        clean = str(id_or_code or "").strip()
        if clean.upper().startswith("#Q") or re.fullmatch(r"[Qq]\d{1,4}", clean):
            digits = clean.lstrip("#Qq")
            norm_code = f"#Q{int(digits):02d}" if digits.isdigit() else clean.upper()
            with self.core_db.session() as session:
                row = session.execute(
                    text(
                        "SELECT id FROM qzone_posts WHERE confirm_code = :code "
                        "AND status = 'PENDING_CONFIRM' ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"code": norm_code},
                ).first()
            if row is None:
                raise LookupError(f"未找到待确认的说说工单 {norm_code}（可能已超时、取消或已执行）")
            return str(row[0])
        return clean

    async def _execute_publish(self, post_id: str) -> dict[str, Any]:
        async with self._lock_for_post(post_id):
            now_iso = self._now_iso()
            with self.core_db.session() as session:
                claimed = session.execute(
                    text(
                        "UPDATE qzone_posts SET status = 'PUBLISHING', updated_at = :ts "
                        "WHERE id = :id AND status IN ('PENDING_CONFIRM', 'FALLBACK_MANUAL', 'FAILED', 'DRAFT')"
                    ),
                    {"id": post_id, "ts": now_iso},
                )
                if int(claimed.rowcount or 0) == 0:
                    existing = session.execute(
                        text("SELECT * FROM qzone_posts WHERE id = :id"),
                        {"id": post_id},
                    ).mappings().first()
                    if existing is None:
                        raise LookupError(f"未找到说说记录: {post_id}")
                    raise ValueError(f"当前状态 {existing['status']} 不允许重复发送")

                row = session.execute(
                    text("SELECT * FROM qzone_posts WHERE id = :id"), {"id": post_id}
                ).mappings().one()

            item = self._format_post_row(row)
            # 再次严格过出口安全哨兵 + 账号安全护盾总阀
            if self.account_shield is not None:
                allowed, shield_reason = self.account_shield.check_outbound_allowed("qzone", consume=True)
                if not allowed:
                    err_now = self._now_iso()
                    with self.core_db.session() as session:
                        session.execute(
                            text(
                                "UPDATE qzone_posts SET status = 'FALLBACK_MANUAL', "
                                "error_message = :err, updated_at = :ts WHERE id = :id"
                            ),
                            {"err": shield_reason[:450], "ts": err_now, "id": post_id},
                        )
                    updated = self.get_post(post_id)
                    assert updated is not None
                    return updated

            safe_text = self.sanitize_qzone_content(str(item["content_text"] or ""))
            root_resolved = self.media_root.resolve()
            img_paths: list[Path] = []
            for rel in item["media_paths"]:
                candidate = (root_resolved / rel).resolve()
                if root_resolved in candidate.parents and candidate.is_file():
                    img_paths.append(candidate)

            try:
                tid = await self.client.publish_shuoshuo(
                    content_text=safe_text,
                    image_files=img_paths,
                    visibility_mode=item["visibility_mode"],
                )
                pub_now = self._now_iso()
                with self.core_db.session() as session:
                    session.execute(
                        text(
                            "UPDATE qzone_posts SET status = 'PUBLISHED', qzone_tid = :tid, "
                            "error_message = NULL, published_at = :ts, updated_at = :ts WHERE id = :id"
                        ),
                        {"tid": tid, "ts": pub_now, "id": post_id},
                    )
            except (QZoneAuthError, QZoneRiskControlError, QZoneError, OneBotAPIError, OSError) as exc:
                err_now = self._now_iso()
                err_text = str(exc)
                if isinstance(exc, QZoneRiskControlError):
                    prefs = self._read_prefs()
                    if prefs.get("freedom_mode") == "OWNER_DIRECT_ALLOWED":
                        prefs["freedom_mode"] = "CONFIRM_REQUIRED"
                        write_global_pref(self.core_db, "_qzone_prefs", prefs)
                        err_text = f"{err_text}（已自动将 QQ 空间自由度降档为 CONFIRM_REQUIRED 防自动风控）"
                    if self.backup_alert is not None:
                        try:
                            await self.backup_alert.send_disconnect_alert(
                                f"QQ 空间触发风控校验：{err_text}"
                            )
                        except (OSError, RuntimeError, ValueError):
                            logger.warning("发送 QQ 空间风控告警失败")
                with self.core_db.session() as session:
                    session.execute(
                        text(
                            "UPDATE qzone_posts SET status = 'FALLBACK_MANUAL', "
                            "error_message = :err, updated_at = :ts WHERE id = :id"
                        ),
                        {"err": err_text[:450], "ts": err_now, "id": post_id},
                    )

            updated = self.get_post(post_id)
            assert updated is not None
            return updated

    async def confirm_post(self, id_or_code: str) -> dict[str, Any]:
        self._expire_stale_pending()
        prefs = self._read_prefs()
        if prefs["freedom_mode"] == "DISABLED":
            raise QZonePermissionError("后台已停用 QQ 空间发送权限（DISABLED）")
        post_id = self._resolve_post_id(id_or_code)
        return await self._execute_publish(post_id)

    async def retry_post(self, post_id: str) -> dict[str, Any]:
        prefs = self._read_prefs()
        if prefs["freedom_mode"] == "DISABLED":
            raise QZonePermissionError("后台已停用 QQ 空间发送权限（DISABLED）")
        return await self._execute_publish(post_id)

    def cancel_post(self, id_or_code: str) -> dict[str, Any]:
        self._expire_stale_pending()
        post_id = self._resolve_post_id(id_or_code)
        now_iso = self._now_iso()
        with self.core_db.session() as session:
            res = session.execute(
                text(
                    "UPDATE qzone_posts SET status = 'CANCELLED', updated_at = :ts "
                    "WHERE id = :id AND status IN ('PENDING_CONFIRM', 'DRAFT', 'FALLBACK_MANUAL')"
                ),
                {"id": post_id, "ts": now_iso},
            )
            if int(res.rowcount or 0) == 0:
                raise ValueError("该说说当前状态无法取消或不存在")
        post = self.get_post(post_id)
        assert post is not None
        return post

    def delete_post(self, post_id: str) -> bool:
        with self.core_db.session() as session:
            res = session.execute(text("DELETE FROM qzone_posts WHERE id = :id"), {"id": post_id})
            deleted = int(res.rowcount or 0) > 0
        if deleted:
            target_dir = (self.media_root / post_id).resolve()
            if self.media_root.resolve() in target_dir.parents and target_dir.exists():
                for child in target_dir.iterdir():
                    if child.is_file():
                        child.unlink(missing_ok=True)
                target_dir.rmdir()
        return deleted


def guess_media_mime(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "image/jpeg"
