"""0-Token 本地富文本卡片解包、六大平台识别与 URL 规范化去重模块（严禁调用任何 LLM/HTTP）。"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING_QUERY_KEYS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "spm",
        "from",
        "isappinstalled",
        "chksm",
        "scene",
        "subscene",
        "clicktime",
        "enterid",
        "pass_ticket",
        "exportkey",
        "poc_token",
        "wx_fmt",
        "tp",
        "xsec_token",
        "xsec_source",
        "tt_from",
        "u_code",
        "sec_uid",
        "share_token",
        "share_from",
        "share_id",
        "share_source",
        "refer_flag",
        "timestamp",
    }
)

_URL_RE = re.compile(r"https?://[^\s<>\"'\]）)]+", re.IGNORECASE)
_HASHTAG_RE = re.compile(r"#([\w\u4e00-\u9fff-]{1,40})")
_XML_ATTR_URL_RE = re.compile(r'\burl=["\'](https?://[^"\']+)["\']', re.IGNORECASE)
_XML_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_XML_DES_RE = re.compile(r"<(?:des|summary)>(.*?)</(?:des|summary)>", re.IGNORECASE | re.DOTALL)

_PLATFORM_LABELS: dict[str, str] = {
    "wechat_mp": "微信公众号",
    "toutiao": "今日头条",
    "zhihu": "知乎",
    "tieba": "百度贴吧",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "github": "GitHub",
    "bilibili": "B站",
    "feishu": "飞书",
    "generic": "通用网页",
}

_HOST_PLATFORM_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("mp.weixin.qq.com", "weixin.qq.com"), "wechat_mp"),
    (("toutiao.com", "toutiaocdn.com", "snssdk.com"), "toutiao"),
    (("zhihu.com",), "zhihu"),
    (("tieba.baidu.com", "wappass.baidu.com"), "tieba"),
    (("douyin.com", "iesdouyin.com"), "douyin"),
    (("xiaohongshu.com", "xhslink.com"), "xiaohongshu"),
    (("github.com", "raw.githubusercontent.com", "gist.github.com"), "github"),
    (("bilibili.com", "b23.tv"), "bilibili"),
    (("feishu.cn", "larkoffice.com"), "feishu"),
)

_APP_NAME_PLATFORM_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("微信", "公众号", "wechat"), "wechat_mp"),
    (("今日头条", "头条", "toutiao"), "toutiao"),
    (("知乎", "zhihu"), "zhihu"),
    (("贴吧", "百度贴吧", "tieba"), "tieba"),
    (("抖音", "douyin", "aweme"), "douyin"),
    (("小红书", "xiaohongshu", "xhs"), "xiaohongshu"),
    (("github",), "github"),
    (("哔哩哔哩", "bilibili", "b站"), "bilibili"),
    (("飞书", "feishu", "lark"), "feishu"),
)


def detect_platform(url: str = "", app_name: str = "", extra_text: str = "") -> tuple[str, str]:
    """0-Token 识别链接或卡片所属平台，返回 (platform_code, platform_label)。"""
    cleaned_url = str(url or "").strip()
    if cleaned_url:
        host = (urlsplit(cleaned_url).hostname or "").lower()
        for domains, code in _HOST_PLATFORM_RULES:
            if any(host == d or host.endswith(f".{d}") for d in domains):
                return code, _PLATFORM_LABELS[code]

    combined_hint = f"{app_name} {extra_text}".lower()
    if combined_hint.strip():
        for keywords, code in _APP_NAME_PLATFORM_RULES:
            if any(kw in combined_hint for kw in keywords):
                return code, _PLATFORM_LABELS[code]

    return "generic", _PLATFORM_LABELS["generic"]


def normalize_url(raw_url: str) -> str:
    """规范化 URL 用于链接级去重：统一协议/域名大小写、移除常见追踪参数与锚点。"""
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if not parsed.scheme or not parsed.netloc:
        return cleaned

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    elif scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]

    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_QUERY_KEYS
    ]
    kept_params.sort(key=lambda item: item[0])
    query = urlencode(kept_params, doseq=True)
    path = parsed.path or "/"
    return urlunsplit((scheme, netloc, path, query, ""))


def extract_urls_from_text(text: str) -> list[str]:
    """从纯文本中提取去重后的 HTTP(S) 链接列表。"""
    seen: set[str] = set()
    urls: list[str] = []
    for match in _URL_RE.findall(text):
        cleaned = match.rstrip(".,;:!?，。；：！？")
        norm = normalize_url(cleaned)
        if norm and norm not in seen:
            seen.add(norm)
            urls.append(cleaned)
    return urls


def _first_nonempty_str(candidates: list[Any]) -> str:
    for item in candidates:
        if isinstance(item, str) and item.strip():
            return item.strip()
    return ""


def _parse_extra_dict(raw_extra: Any) -> dict[str, Any]:
    if isinstance(raw_extra, dict):
        return raw_extra
    if isinstance(raw_extra, str) and raw_extra.strip().startswith("{"):
        try:
            loaded = json.loads(raw_extra)
            return loaded if isinstance(loaded, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def unpack_json_card(raw_payload: str | dict[str, Any]) -> dict[str, Any] | None:
    """本地 0-Token 解析六大平台 QQ JSON 分享卡片，失败返回 None。"""
    data: dict[str, Any] | None = None
    if isinstance(raw_payload, dict):
        data = raw_payload
    elif isinstance(raw_payload, str):
        text = raw_payload.strip()
        if not text:
            return None
        try:
            loaded = json.loads(text)
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            return None

    if not data:
        return None

    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    detail = meta.get("detail_1") if isinstance(meta.get("detail_1"), dict) else {}
    news = meta.get("news") if isinstance(meta.get("news"), dict) else {}
    music = meta.get("music") if isinstance(meta.get("music"), dict) else {}
    miniapp = meta.get("miniapp") if isinstance(meta.get("miniapp"), dict) else {}
    video = meta.get("video") if isinstance(meta.get("video"), dict) else {}
    share = meta.get("share") if isinstance(meta.get("share"), dict) else {}
    extra = _parse_extra_dict(data.get("extra"))

    host_obj = detail.get("host") if isinstance(detail.get("host"), dict) else {}
    author = _first_nonempty_str(
        [
            detail.get("author"),
            news.get("source"),
            share.get("author"),
            video.get("author"),
            host_obj.get("nick"),
            data.get("author"),
        ]
    )

    title = _first_nonempty_str(
        [
            detail.get("desc"),
            news.get("title"),
            miniapp.get("title"),
            video.get("title"),
            share.get("title"),
            music.get("title"),
            data.get("prompt"),
            detail.get("title"),
        ]
    )
    summary = _first_nonempty_str(
        [
            news.get("desc"),
            miniapp.get("desc"),
            video.get("desc"),
            share.get("desc"),
            music.get("desc"),
            data.get("desc"),
            host_obj.get("nick"),
        ]
    )
    target_url = _first_nonempty_str(
        [
            detail.get("qqdocurl"),
            detail.get("url"),
            news.get("jumpUrl"),
            miniapp.get("jumpUrl"),
            miniapp.get("url"),
            video.get("jumpUrl"),
            video.get("url"),
            share.get("jumpUrl"),
            share.get("url"),
            music.get("jumpUrl"),
            extra.get("url"),
            extra.get("jumpUrl"),
            data.get("url"),
        ]
    )
    if not target_url:
        embedded = extract_urls_from_text(f"{title} {summary} {data.get('prompt', '')}")
        if embedded:
            target_url = embedded[0]

    cover_url = _first_nonempty_str(
        [
            detail.get("preview"),
            news.get("preview"),
            miniapp.get("preview"),
            video.get("preview"),
            share.get("preview"),
            detail.get("icon"),
            music.get("preview"),
        ]
    )
    if cover_url.startswith("//"):
        cover_url = f"https:{cover_url}"

    app_name = _first_nonempty_str(
        [
            detail.get("title"),
            news.get("tag"),
            miniapp.get("tag"),
            video.get("tag"),
            share.get("tag"),
            data.get("app"),
            "QQ分享卡片",
        ]
    )

    if not target_url and not title:
        return None

    platform, platform_label = detect_platform(
        url=target_url,
        app_name=app_name,
        extra_text=f"{data.get('app', '')} {data.get('prompt', '')} {title}",
    )

    return {
        "card_format": "JSON",
        "app_name": app_name,
        "platform": platform,
        "platform_label": platform_label,
        "title": title,
        "summary": summary,
        "author": author,
        "cover_url": normalize_url(cover_url) if cover_url.startswith("http") else cover_url,
        "target_url": target_url,
        "normalized_url": normalize_url(target_url) if target_url else "",
    }


def unpack_xml_card(raw_xml: str) -> dict[str, Any] | None:
    """使用非递归正则安全提取 QQ XML 卡片信息，彻底规避 XML 实体扩展攻击。"""
    if not raw_xml or not raw_xml.strip():
        return None
    url_match = _XML_ATTR_URL_RE.search(raw_xml)
    title_match = _XML_TITLE_RE.search(raw_xml)
    des_match = _XML_DES_RE.search(raw_xml)

    target_url = url_match.group(1).strip() if url_match else ""
    title = title_match.group(1).strip() if title_match else ""
    summary = des_match.group(1).strip() if des_match else ""
    if not target_url and not title:
        return None

    platform, platform_label = detect_platform(url=target_url, extra_text=f"{title} {summary}")
    return {
        "card_format": "XML",
        "app_name": "XML分享卡片",
        "platform": platform,
        "platform_label": platform_label,
        "title": title,
        "summary": summary,
        "author": "",
        "cover_url": "",
        "target_url": target_url,
        "normalized_url": normalize_url(target_url) if target_url else "",
    }


def unpack_share_text_hint(raw_text: str) -> dict[str, Any] | None:
    """0-Token 解析抖音/小红书/头条/知乎/贴吧/公众号口令分享纯文本。"""
    cleaned = str(raw_text or "").strip()
    if not cleaned:
        return None
    urls = extract_urls_from_text(cleaned)
    if not urls:
        return None
    target_url = urls[0]
    platform, platform_label = detect_platform(url=target_url, extra_text=cleaned)
    hashtags = list(dict.fromkeys(_HASHTAG_RE.findall(cleaned)))
    summary = _URL_RE.sub("", cleaned).strip()
    return {
        "card_format": "SHARE_TEXT",
        "platform": platform,
        "platform_label": platform_label,
        "target_url": target_url,
        "normalized_url": normalize_url(target_url),
        "summary": summary,
        "hashtags": hashtags,
    }
