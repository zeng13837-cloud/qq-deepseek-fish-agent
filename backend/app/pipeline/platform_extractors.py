"""六大外部平台插件化分级解析器（0-Token 纯本地抽取，严禁任何反爬/登录墙绕过逻辑）。

预留未来扩展插件位（如 B 站字幕、更多资讯源），通过 PipelineRegistry 注册装配。
"""

from __future__ import annotations

import html
import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit

import trafilatura

from app.pipeline.contracts import (
    AntiCrawlError,
    PlatformExtractorProtocol,
    PlatformExtractResult,
)

_META_PROP_RE = re.compile(
    r'<meta\s+[^>]*?(?:property|name)=["\']([^"\']+)["\'][^>]*?content=["\']([^"\']*)["\']',
    re.IGNORECASE,
)
_META_PROP_REV_RE = re.compile(
    r'<meta\s+[^>]*?content=["\']([^"\']*)["\'][^>]*?(?:property|name)=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_TITLE_TAG_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_HASHTAG_RE = re.compile(r"#([\w\u4e00-\u9fff-]{1,40})")
_WECHAT_VAR_RE = re.compile(r'var\s+(msg_title|nickname|publish_time|ct)\s*=\s*["\']([^"\']*)["\']')
_JSON_SCRIPT_RE = re.compile(
    r'<script[^>]+id=["\']RENDER_DATA["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_XHS_STATE_RE = re.compile(
    r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*(?:;|</script>)",
    re.IGNORECASE | re.DOTALL,
)
_TIEBA_POST_RE = re.compile(
    r'class=["\'][^"\']*d_post_content[^"\']*["\'][^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)

_BASE_ANTI_CRAWL_MARKERS = (
    "cf-challenge",
    "verify you are human",
    "enable javascript and cookies",
    "环境异常",
    "人机验证",
    "access denied",
)

_NOISE_LINES_RE = re.compile(
    r"^(?:点击上方蓝字|关注我们|阅读原文|打开\s*app|下载\s*app|赞同\s*\d*|收藏\s*\d*|喜欢就点个在看吧|转发|分享至朋友圈)$",
    re.IGNORECASE,
)


def _extract_meta_map(html_text: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for key, val in _META_PROP_RE.findall(html_text):
        meta[key.strip().lower()] = html.unescape(val.strip())
    for val, key in _META_PROP_REV_RE.findall(html_text):
        k = key.strip().lower()
        if k not in meta:
            meta[k] = html.unescape(val.strip())
    if "title" not in meta:
        m_title = _TITLE_TAG_RE.search(html_text)
        if m_title:
            meta["title"] = html.unescape(_TAG_STRIP_RE.sub("", m_title.group(1)).strip())
    return meta


def _clean_article_lines(text_val: str) -> str:
    kept: list[str] = []
    for line in text_val.splitlines():
        s = line.strip()
        if not s:
            if kept and kept[-1] != "":
                kept.append("")
            continue
        if _NOISE_LINES_RE.match(s):
            continue
        kept.append(s)
    return "\n".join(kept).strip()


def _run_trafilatura(url: str, html_text: str) -> tuple[str, str, str, str]:
    extracted = trafilatura.bare_extraction(
        html_text,
        url=url,
        with_metadata=True,
        include_tables=True,
        include_formatting=True,
        as_dict=True,
    )
    if not isinstance(extracted, dict):
        return "", "", "", ""
    return (
        str(extracted.get("title") or "").strip(),
        str(extracted.get("text") or "").strip(),
        str(extracted.get("author") or "").strip(),
        str(extracted.get("date") or "").strip(),
    )


def _ensure_no_anti_crawl(
    html_text: str,
    extracted_len: int,
    *,
    extra_markers: tuple[str, ...],
    platform_label: str,
    min_len: int = 50,
) -> None:
    lowered = html_text.lower()
    markers = (*_BASE_ANTI_CRAWL_MARKERS, *extra_markers)
    hit = any(m.lower() in lowered for m in markers)
    if (hit and extracted_len < 200) or extracted_len < min_len:
        raise AntiCrawlError(
            f"{platform_label}触发登录墙、安全验证或正文过短（禁止绕过反爬），"
            "请使用后台「一键手工粘贴正文」或「拖入长截图补录」无损接续"
        )


def _format_article_md(
    *,
    url: str,
    platform_label: str,
    title: str,
    author: str,
    published_at: str,
    body_md: str,
    cover_url: str = "",
    tags: list[str] | None = None,
) -> str:
    lines = [
        f"# {title or f'{platform_label}归档'}",
        f"- 平台：{platform_label}",
        f"- 来源链接：{url}",
    ]
    if author:
        lines.append(f"- 作者：{author}")
    if published_at:
        lines.append(f"- 发布时间：{published_at}")
    if cover_url:
        lines.append(f"- 封面图：{cover_url}")
    if tags:
        lines.append(f"- 标签：{'、'.join(tags)}")
    lines.extend(["", body_md.strip()])
    return "\n".join(lines).strip()


class _BaseArticleExtractor:
    """图文主平台共用分级抽取基类。"""

    platform_code: str = "generic"
    platform_label: str = "通用网页"
    domains: tuple[str, ...] = ()
    anti_crawl_markers: tuple[str, ...] = ()

    def matches(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return any(host == d or host.endswith(f".{d}") for d in self.domains)

    def _custom_extract(
        self, url: str, html_text: str, meta: dict[str, str]
    ) -> tuple[str, str, str, str]:
        del url, html_text, meta
        return "", "", "", ""

    def extract(self, url: str, html_text: str) -> PlatformExtractResult:
        meta = _extract_meta_map(html_text)
        t_title, t_body, t_author, t_date = _run_trafilatura(url, html_text)
        c_title, c_body, c_author, c_date = self._custom_extract(url, html_text, meta)

        title = c_title or t_title or meta.get("og:title") or meta.get("title") or ""
        author = c_author or t_author or meta.get("author") or ""
        published_at = c_date or t_date or meta.get("article:published_time") or ""
        cover_url = meta.get("og:image") or ""
        raw_body = c_body if len(c_body) > len(t_body) else t_body
        body_md = _clean_article_lines(raw_body)

        _ensure_no_anti_crawl(
            html_text,
            len(body_md),
            extra_markers=self.anti_crawl_markers,
            platform_label=self.platform_label,
        )
        full_md = _format_article_md(
            url=url,
            platform_label=self.platform_label,
            title=title,
            author=author,
            published_at=published_at,
            body_md=body_md,
            cover_url=cover_url,
        )
        return PlatformExtractResult(
            platform=self.platform_code,
            platform_label=self.platform_label,
            title=title,
            content_md=full_md,
            author=author,
            published_at=published_at,
            cover_url=cover_url,
        )


class WechatMpExtractor(_BaseArticleExtractor):
    """微信公众号文章抽取器。"""

    platform_code = "wechat_mp"
    platform_label = "微信公众号"
    domains = ("mp.weixin.qq.com", "weixin.qq.com")
    anti_crawl_markers = ("当前环境异常", "去验证", "该内容已被发布者删除", "此内容因违规无法查看")

    def _custom_extract(
        self, url: str, html_text: str, meta: dict[str, str]
    ) -> tuple[str, str, str, str]:
        del url
        vars_map = {k: html.unescape(v.strip()) for k, v in _WECHAT_VAR_RE.findall(html_text)}
        title = vars_map.get("msg_title") or meta.get("og:title") or ""
        author = vars_map.get("nickname") or meta.get("author") or ""
        pub = vars_map.get("publish_time") or ""
        m_js = re.search(
            r'id=["\']js_content["\'][^>]*>(.*?)</div>\s*(?:<script|<div\s+class=["\']rich_media_tool)',
            html_text,
            re.IGNORECASE | re.DOTALL,
        )
        body = ""
        if m_js:
            plain = html.unescape(_TAG_STRIP_RE.sub("\n", m_js.group(1)))
            body = _clean_article_lines(plain)
        return title, body, author, pub


class ToutiaoExtractor(_BaseArticleExtractor):
    """今日头条文章抽取器（兼顾 RENDER_DATA）。"""

    platform_code = "toutiao"
    platform_label = "今日头条"
    domains = ("toutiao.com", "toutiaocdn.com", "snssdk.com")
    anti_crawl_markers = ("请完成安全验证", "验证后即可继续访问", "ttwid")

    def _custom_extract(
        self, url: str, html_text: str, meta: dict[str, str]
    ) -> tuple[str, str, str, str]:
        del url, meta
        m_rd = _JSON_SCRIPT_RE.search(html_text)
        if not m_rd:
            return "", "", "", ""
        try:
            decoded = unquote(m_rd.group(1).strip())
            data = json.loads(decoded)
        except (ValueError, json.JSONDecodeError):
            return "", "", "", ""
        if not isinstance(data, dict):
            return "", "", "", ""
        article = data.get("article") or data.get("data") or {}
        if not isinstance(article, dict):
            return "", "", "", ""
        title = str(article.get("title") or "").strip()
        raw_content = str(article.get("content") or "").strip()
        body = _clean_article_lines(html.unescape(_TAG_STRIP_RE.sub("\n", raw_content)))
        author = str((article.get("user") or {}).get("name") or article.get("source") or "").strip()
        pub = str(article.get("publish_time") or "").strip()
        return title, body, author, pub


class ZhihuExtractor(_BaseArticleExtractor):
    """知乎问答/专栏抽取器。"""

    platform_code = "zhihu"
    platform_label = "知乎"
    domains = ("zhihu.com",)
    anti_crawl_markers = ("登录即可查看", "安全验证", "zse-ck", "unhuman", "请先登录")


class TiebaExtractor(_BaseArticleExtractor):
    """百度贴吧帖子抽取器。"""

    platform_code = "tieba"
    platform_label = "百度贴吧"
    domains = ("tieba.baidu.com", "wappass.baidu.com")
    anti_crawl_markers = ("百度安全验证", "网络不给力", "该贴已被删除")

    def _custom_extract(
        self, url: str, html_text: str, meta: dict[str, str]
    ) -> tuple[str, str, str, str]:
        del url, meta
        floors = []
        for idx, raw_floor in enumerate(_TIEBA_POST_RE.findall(html_text), start=1):
            cleaned = _clean_article_lines(html.unescape(_TAG_STRIP_RE.sub("\n", raw_floor)))
            if cleaned:
                floors.append(f"### {idx} 楼\n\n{cleaned}")
        return "", "\n\n".join(floors), "", ""


class _BaseShortFeedExtractor:
    """短视频/图文流平台分级解析：优先抽取分享文案、标题、标签、封面与核心摘要。"""

    platform_code: str = ""
    platform_label: str = ""
    domains: tuple[str, ...] = ()
    anti_crawl_markers: tuple[str, ...] = ()

    def matches(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return any(host == d or host.endswith(f".{d}") for d in self.domains)

    def _extract_feed_fields(
        self, html_text: str, meta: dict[str, str]
    ) -> tuple[str, str, str, str, list[str]]:
        del html_text
        title = meta.get("og:title") or meta.get("title") or ""
        desc = meta.get("og:description") or meta.get("description") or ""
        author = meta.get("author") or ""
        cover = meta.get("og:image") or ""
        tags = list(dict.fromkeys(_HASHTAG_RE.findall(f"{title} {desc}")))
        return title, desc, author, cover, tags

    def extract(self, url: str, html_text: str) -> PlatformExtractResult:
        meta = _extract_meta_map(html_text)
        title, desc, author, cover, tags = self._extract_feed_fields(html_text, meta)
        combined_len = len((title + desc).strip())
        _ensure_no_anti_crawl(
            html_text,
            combined_len,
            extra_markers=self.anti_crawl_markers,
            platform_label=self.platform_label,
            min_len=16,
        )
        summary_body = desc.strip() or title.strip()
        full_md = _format_article_md(
            url=url,
            platform_label=self.platform_label,
            title=title or f"{self.platform_label}分享摘要",
            author=author,
            published_at="",
            body_md=f"## 分享文案与核心摘要\n\n{summary_body}",
            cover_url=cover,
            tags=tags,
        )
        return PlatformExtractResult(
            platform=self.platform_code,
            platform_label=self.platform_label,
            title=title or f"{self.platform_label}分享摘要",
            content_md=full_md,
            author=author,
            cover_url=cover,
            tags=tags,
            metadata={"graded_mode": "short_feed_summary"},
        )


class DouyinExtractor(_BaseShortFeedExtractor):
    """抖音分级抽取器（优先抽取分享文案/标题/标签/封面）。"""

    platform_code = "douyin"
    platform_label = "抖音"
    domains = ("douyin.com", "iesdouyin.com")
    anti_crawl_markers = ("验证码中间页", "滑动拼图", "请先登录抖音")

    def _extract_feed_fields(
        self, html_text: str, meta: dict[str, str]
    ) -> tuple[str, str, str, str, list[str]]:
        title, desc, author, cover, tags = super()._extract_feed_fields(html_text, meta)
        m_rd = _JSON_SCRIPT_RE.search(html_text)
        if m_rd:
            try:
                data = json.loads(unquote(m_rd.group(1).strip()))
                if isinstance(data, dict):
                    item = data.get("aweme_detail") or data.get("video") or data
                    if isinstance(item, dict):
                        desc = str(item.get("desc") or desc).strip()
                        title = str(item.get("title") or title or desc[:40]).strip()
                        author = str(
                            (item.get("author") or {}).get("nickname") or author
                        ).strip()
                        cover = str(
                            ((item.get("cover") or {}).get("url_list") or [""])[0] or cover
                        ).strip()
                        tags = list(dict.fromkeys([*tags, *_HASHTAG_RE.findall(f"{title} {desc}")]))
            except (ValueError, json.JSONDecodeError, TypeError):
                pass
        return title, desc, author, cover, tags


class XiaohongshuExtractor(_BaseShortFeedExtractor):
    """小红书分级抽取器（优先抽取分享文案/标题/标签/封面，遇登录墙立即降级）。"""

    platform_code = "xiaohongshu"
    platform_label = "小红书"
    domains = ("xiaohongshu.com", "xhslink.com")
    anti_crawl_markers = ("登录探索更多", "扫码登录", "/website-login/", "当前笔记暂时无法浏览")

    def _extract_feed_fields(
        self, html_text: str, meta: dict[str, str]
    ) -> tuple[str, str, str, str, list[str]]:
        title, desc, author, cover, tags = super()._extract_feed_fields(html_text, meta)
        m_st = _XHS_STATE_RE.search(html_text)
        if m_st:
            try:
                state = json.loads(m_st.group(1))
                note = ((state.get("note") or {}).get("noteDetailMap") or {})
                if isinstance(note, dict) and note:
                    first_val = next(iter(note.values()))
                    detail = first_val.get("note") if isinstance(first_val, dict) else None
                    if isinstance(detail, dict):
                        title = str(detail.get("title") or title).strip()
                        desc = str(detail.get("desc") or desc).strip()
                        author = str((detail.get("user") or {}).get("nickname") or author).strip()
                        tags = list(
                            dict.fromkeys([*tags, *_HASHTAG_RE.findall(f"{title} {desc}")])
                        )
            except (ValueError, json.JSONDecodeError, TypeError):
                pass
        if not tags and meta.get("keywords"):
            tags = [k.strip() for k in meta["keywords"].split(",") if k.strip()][:8]
        return title, desc, author, cover, tags


class GenericWebExtractor(_BaseArticleExtractor):
    """通用网页兜底抽取器。"""

    platform_code = "generic"
    platform_label = "通用网页"
    domains = ()

    def matches(self, url: str) -> bool:
        del url
        return True


def register_builtin_platform_extractors(registry: Any) -> None:
    """向 PipelineRegistry 注册六大平台与通用网页抽取插件（预留 B 站字幕等后续扩展位）。"""
    for extractor in (
        WechatMpExtractor(),
        ToutiaoExtractor(),
        ZhihuExtractor(),
        TiebaExtractor(),
        DouyinExtractor(),
        XiaohongshuExtractor(),
        GenericWebExtractor(),
    ):
        registry.register_platform_extractor(extractor)


def build_default_platform_extractors() -> list[PlatformExtractorProtocol]:
    """供独立实例化 MultimodalParser 使用的默认六平台 + 通用抽取器列表。"""
    return [
        WechatMpExtractor(),
        ToutiaoExtractor(),
        ZhihuExtractor(),
        TiebaExtractor(),
        DouyinExtractor(),
        XiaohongshuExtractor(),
        GenericWebExtractor(),
    ]
