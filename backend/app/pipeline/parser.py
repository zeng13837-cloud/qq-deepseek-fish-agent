"""第 1 段管线：附件费用/扫描件 0-Token 预估、SSRF 安全网页抓取与人工批准解析器。"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import difflib
import io
import ipaddress
import logging
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import docx
import httpx
import openpyxl
import pymupdf
from PIL import Image, UnidentifiedImageError
from pptx import Presentation
from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.gateway.finops_breaker import FinOpsGateway, is_local_or_lan_base_url
from app.pipeline.card_unpacker import detect_platform
from app.pipeline.contracts import (
    AntiCrawlError,
    ApprovalRequiredError,
    ParseEstimate,
    ParseOutput,
    ParserProtocol,
    PlatformExtractorProtocol,
    UnsafeUrlError,
    UnsupportedFormatError,
)
from app.pipeline.platform_extractors import build_default_platform_extractors
from app.pipeline.text_utils import now_cst_iso
from app.services.ingest import stream_save_bytes_to_vault

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_ALLOWED_PORTS = frozenset({80, 443, 8080, 8443})
_TEXT_EXTENSIONS = frozenset({".txt", ".md", ".markdown", ".csv", ".log", ".json"})
_EXCEL_EXTENSIONS = frozenset({".xlsx", ".xlsm"})
_LONG_SCREENSHOT_ASPECT_THRESHOLD = 2.5
_LONG_SCREENSHOT_MIN_HEIGHT = 2000
_LONG_SCREENSHOT_FORCE_HEIGHT = 3200
_LONG_SCREENSHOT_MAX_SEGMENTS = 12
_HOST_FREE_RAM_WARN_GB = 4.0


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


class SafeUrlFetcher:
    """带 SSRF 全跳校验、DNS Rebinding 防护与响应体上限防护的网页抓取器。"""

    def __init__(
        self,
        settings: Settings,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        dns_resolver: Callable[..., Any] | None = None,
    ) -> None:
        self.settings = settings
        self._http_client_factory = http_client_factory
        self._dns_resolver = dns_resolver or socket.getaddrinfo

    async def validate_and_resolve_url(self, raw_url: str) -> tuple[str, str]:
        """异步校验协议、端口与全解析 IP（含 IPv4-mapped IPv6），返回 (规范URL, 锁定公网IP)。"""
        cleaned = raw_url.strip()
        parsed = urlsplit(cleaned)
        scheme = parsed.scheme.lower()
        if scheme not in _ALLOWED_SCHEMES or not parsed.netloc:
            raise UnsafeUrlError(f"不支持或非法的 URL 协议: {raw_url}")
        if parsed.username is not None or parsed.password is not None:
            raise UnsafeUrlError("禁止访问携带凭据认证段的 URL")

        hostname = (parsed.hostname or "").strip().rstrip(".")
        if not hostname:
            raise UnsafeUrlError(f"URL 缺少有效主机名: {raw_url}")
        if hostname.lower() in {"localhost", "localhost.localdomain"}:
            raise UnsafeUrlError(f"触发 SSRF 防护: 禁止访问本机地址 {hostname}")

        port = parsed.port or (443 if scheme == "https" else 80)
        if port not in _ALLOWED_PORTS:
            raise UnsafeUrlError(f"触发 SSRF 防护: 不允许访问非常规端口 {port}")

        try:
            literal_ip = ipaddress.ip_address(hostname)
        except ValueError:
            literal_ip = None

        if literal_ip is not None:
            if _is_blocked_ip(literal_ip):
                raise UnsafeUrlError(f"触发 SSRF 防护: 禁止访问内网或保留 IP {literal_ip}")
            return cleaned, str(literal_ip)

        try:
            addr_infos = await asyncio.to_thread(
                self._dns_resolver, hostname, port, type=socket.SOCK_STREAM
            )
        except OSError as exc:
            raise AntiCrawlError(f"域名解析失败 ({hostname}): {exc}") from exc

        if not addr_infos:
            raise AntiCrawlError(f"域名未返回有效 IP 地址: {hostname}")

        pinned_ip = ""
        for info in addr_infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            raw_ip = str(sockaddr[0]).split("%")[0]
            try:
                resolved_ip = ipaddress.ip_address(raw_ip)
            except ValueError as exc:
                raise UnsafeUrlError(f"解析出非法 IP 格式: {raw_ip}") from exc
            if _is_blocked_ip(resolved_ip):
                raise UnsafeUrlError(f"触发 SSRF 防护: {hostname} 解析至受限内网 IP {resolved_ip}")
            if not pinned_ip:
                pinned_ip = str(resolved_ip)

        if not pinned_ip:
            raise AntiCrawlError(f"域名未返回可连接的 IP 地址: {hostname}")
        return cleaned, pinned_ip

    def _build_client(self) -> httpx.AsyncClient:
        if self._http_client_factory is not None:
            return self._http_client_factory()
        # SSRF 强安全模式：直连不继承环境变量代理，防止绕道访问代理所在内网
        return httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=8.0),
            follow_redirects=False,
            trust_env=False,
            proxy=None,
        )

    @staticmethod
    def _pin_request_target(current_url: str, pinned_ip: str) -> tuple[str, dict[str, str], dict[str, Any]]:
        """将请求目标锁定到已校验公网 IP 并注入 Host 与 TLS SNI，彻底消除 DNS Rebinding TOCTOU。"""
        parsed = urlsplit(current_url)
        hostname = (parsed.hostname or "").strip()
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
        path_part = parsed.path or "/"
        query_part = f"?{parsed.query}" if parsed.query else ""
        pinned_url = f"{parsed.scheme}://{ip_host}:{port}{path_part}{query_part}"
        extra_headers = {"Host": parsed.netloc}
        extensions = {"sni_hostname": hostname} if parsed.scheme.lower() == "https" else {}
        return pinned_url, extra_headers, extensions

    async def fetch_html(
        self,
        url: str,
        *,
        max_bytes: int = 5 * 1024 * 1024,
        max_redirects: int = 5,
    ) -> tuple[str, str]:
        """禁用自动跳转并逐跳锁定公网 IP 复检 SSRF，安全拉取网页 HTML 正文。"""
        current_url, pinned_ip = await self.validate_and_resolve_url(url)
        base_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }

        async with self._build_client() as client:
            for _ in range(max_redirects + 1):
                current_url, pinned_ip = await self.validate_and_resolve_url(current_url)
                req_headers = dict(base_headers)
                req_extensions: dict[str, Any] = {}
                target_url = current_url
                if self._http_client_factory is None:
                    target_url, host_hdrs, req_extensions = self._pin_request_target(
                        current_url, pinned_ip
                    )
                    req_headers.update(host_hdrs)

                try:
                    async with client.stream(
                        "GET",
                        target_url,
                        headers=req_headers,
                        extensions=req_extensions,
                        follow_redirects=False,
                    ) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            location = str(resp.headers.get("location") or "").strip()
                            if not location:
                                raise AntiCrawlError("网页重定向缺少 Location 头")
                            current_url = urljoin(current_url, location)
                            continue

                        if resp.status_code in (401, 403, 429) or resp.status_code >= 400:
                            raise AntiCrawlError(
                                f"目标网页返回 HTTP {resp.status_code}，可能存在反爬拦截，请使用手工粘贴补录"
                            )

                        content_len = resp.headers.get("content-length")
                        if content_len and content_len.isdigit() and int(content_len) > max_bytes:
                            raise AntiCrawlError("网页响应体超过 5MB 上限，请手工复制关键正文补录")

                        chunks: list[bytes] = []
                        total_read = 0
                        async for chunk in resp.aiter_bytes(65536):
                            total_read += len(chunk)
                            if total_read > max_bytes:
                                raise AntiCrawlError("网页流式体积超过 5MB 上限")
                            chunks.append(chunk)

                        raw_bytes = b"".join(chunks)
                        encoding = resp.encoding or "utf-8"
                        try:
                            html_text = raw_bytes.decode(encoding, errors="strict")
                        except (LookupError, UnicodeDecodeError):
                            html_text = raw_bytes.decode("utf-8", errors="ignore") or raw_bytes.decode(
                                "gb18030", errors="ignore"
                            )
                        return current_url, html_text
                except httpx.HTTPError as exc:
                    raise AntiCrawlError(f"抓取网页网络异常: {exc}") from exc

        raise AntiCrawlError("网页重定向次数超过限制，请手工粘贴正文")


def _detect_pdf_scan_metrics(pdf_path: Path) -> tuple[int, int, float, bool]:
    """用 PyMuPDF 本地检测 PDF 总页数与扫描图片页占比（0-Token）。"""
    with pymupdf.open(pdf_path) as doc:
        total_pages = len(doc)
        if total_pages == 0:
            return 0, 0, 0.0, False
        scanned_pages = 0
        for page in doc:
            txt = page.get_text().strip()
            imgs = page.get_images(full=False)
            if len(txt) < 30 and len(imgs) > 0:
                scanned_pages += 1
        ratio = round(scanned_pages / total_pages, 4)
        return total_pages, scanned_pages, ratio, ratio >= 0.5


def _extract_pdf_text_sync(pdf_path: Path) -> str:
    """提取纯文本 PDF 全部页面内容为 Markdown。"""
    sections: list[str] = []
    with pymupdf.open(pdf_path) as doc:
        for idx, page in enumerate(doc, start=1):
            page_txt = page.get_text().strip()
            if page_txt:
                sections.append(f"## 第 {idx} 页\n\n{page_txt}")
    return "\n\n".join(sections).strip()


def _render_pdf_pages_png_sync(pdf_path: Path, max_pages: int) -> list[tuple[int, bytes]]:
    """按受控 DPI（150）渲染扫描件 PDF 页面为 PNG 字节流，防止低内存容器 OOM。"""
    rendered: list[tuple[int, bytes]] = []
    with pymupdf.open(pdf_path) as doc:
        limit = min(len(doc), max(1, max_pages))
        for idx in range(limit):
            pix = doc[idx].get_pixmap(dpi=150)
            rendered.append((idx + 1, pix.tobytes("png")))
    return rendered


def _escape_md_cell(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip().replace("\n", " ").replace("|", r"\|")


def _extract_docx_sync(docx_path: Path) -> str:
    """读取 Word .docx 段落与表格并转为标准 Markdown。"""
    doc = docx.Document(docx_path)
    parts: list[str] = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        rows_md: list[str] = []
        for r_idx, row in enumerate(table.rows):
            cells = [_escape_md_cell(c.text) for c in row.cells]
            rows_md.append("| " + " | ".join(cells) + " |")
            if r_idx == 0 and cells:
                rows_md.append("| " + " | ".join("---" for _ in cells) + " |")
        if rows_md:
            parts.append("\n".join(rows_md))
    return "\n\n".join(parts).strip()


def _extract_xlsx_sync(xlsx_path: Path, max_rows_per_sheet: int = 5000) -> str:
    """以只读流式模式解析 Excel 工作簿表格内容。"""
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    sections: list[str] = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            table_lines: list[str] = []
            for row_idx, row in enumerate(ws.iter_rows(values_only=True)):
                if row_idx >= max_rows_per_sheet:
                    table_lines.append(f"\n*(已截断，超过单表 {max_rows_per_sheet} 行上限)*")
                    break
                if not any(cell is not None and str(cell).strip() for cell in row):
                    continue
                vals = [_escape_md_cell(cell) for cell in row]
                table_lines.append("| " + " | ".join(vals) + " |")
                if len(table_lines) == 1 and vals:
                    table_lines.append("| " + " | ".join("---" for _ in vals) + " |")
            if table_lines:
                sections.append(f"## 工作表：{sheet_name}\n\n" + "\n".join(table_lines))
    finally:
        wb.close()
    return "\n\n".join(sections).strip()


def _extract_pptx_sync(pptx_path: Path) -> str:
    """纯本地 0-Token 提取 PowerPoint (.pptx) 幻灯片标题、正文、表格与演讲者备注。"""
    prs = Presentation(str(pptx_path))
    slides_md: list[str] = []
    for slide_idx, slide in enumerate(prs.slides, start=1):
        lines: list[str] = []
        slide_title = ""
        if slide.shapes.title and slide.shapes.title.text:
            slide_title = slide.shapes.title.text.strip()
        heading = f"## 第 {slide_idx} 页" + (f"：{slide_title}" if slide_title else "")
        lines.append(heading)

        for shape in slide.shapes:
            if shape == slide.shapes.title:
                continue
            if getattr(shape, "has_text_frame", False):
                for para in shape.text_frame.paragraphs:
                    txt = para.text.strip()
                    if txt:
                        lines.append(f"- {txt}")
            if getattr(shape, "has_table", False):
                table_rows: list[str] = []
                for r_idx, row in enumerate(shape.table.rows):
                    cells = [_escape_md_cell(cell.text) for cell in row.cells]
                    table_rows.append("| " + " | ".join(cells) + " |")
                    if r_idx == 0 and cells:
                        table_rows.append("| " + " | ".join("---" for _ in cells) + " |")
                if table_rows:
                    lines.append("\n".join(table_rows))

        try:
            notes_slide = slide.notes_slide
            if notes_slide and notes_slide.notes_text_frame:
                notes_txt = notes_slide.notes_text_frame.text.strip()
                if notes_txt:
                    lines.append(f"> 演讲备注：{notes_txt}")
        except (AttributeError, KeyError, ValueError) as exc:
            logging.getLogger(__name__).debug("读取 PPTX 演讲备注跳过: %s", exc)

        if len(lines) > 1 or slide_title:
            slides_md.append("\n\n".join(lines))
    return "\n\n".join(slides_md).strip()


def _compute_long_screenshot_windows(width: int, height: int) -> tuple[bool, list[tuple[int, int]]]:
    """0-Token 计算长截图垂直重叠切图窗口列表 [(top, bottom), ...]。"""
    if width <= 0 or height <= 0:
        return False, [(0, max(1, height))]
    aspect_ratio = height / max(1, width)
    is_long = (
        width >= 160
        and (
            (height >= _LONG_SCREENSHOT_MIN_HEIGHT and aspect_ratio >= _LONG_SCREENSHOT_ASPECT_THRESHOLD)
            or height >= _LONG_SCREENSHOT_FORCE_HEIGHT
        )
    )
    if not is_long:
        return False, [(0, height)]

    window_h = max(900, min(1800, int(width * 1.8)))
    if height <= window_h:
        return False, [(0, height)]

    overlap_h = max(120, min(360, int(window_h * 0.18)))
    step = max(240, window_h - overlap_h)

    windows: list[tuple[int, int]] = []
    top = 0
    while top < height:
        bottom = min(height, top + window_h)
        windows.append((top, bottom))
        if bottom >= height:
            break
        top += step

    if len(windows) > _LONG_SCREENSHOT_MAX_SEGMENTS:
        # 极端超长图时自适应扩大单窗步长，守住切片上限与容器内存安全
        adj_step = max(240, (height - window_h) // (_LONG_SCREENSHOT_MAX_SEGMENTS - 1) + 1)
        adj_window = min(height, adj_step + overlap_h)
        windows = []
        top = 0
        while top < height:
            bottom = min(height, top + adj_window)
            windows.append((top, bottom))
            if bottom >= height or len(windows) >= _LONG_SCREENSHOT_MAX_SEGMENTS:
                break
            top += adj_step
        if windows and windows[-1][1] < height:
            last_top = max(0, height - adj_window)
            windows[-1] = (last_top, height)

    return len(windows) > 1, windows


def _inspect_image_metrics_sync(img_path: Path) -> dict[str, Any]:
    """纯本地 0-Token 读取图片尺寸并判定是否为需要重叠分段切图的长截图。"""
    with Image.open(img_path) as im:
        width, height = im.size
    is_long, windows = _compute_long_screenshot_windows(width, height)
    return {
        "width": int(width),
        "height": int(height),
        "aspect_ratio": round(height / max(1, width), 3),
        "is_long_screenshot": is_long,
        "segment_count": len(windows),
        "windows": windows,
    }


def _slice_long_screenshot_sync(img_path: Path) -> tuple[dict[str, Any], list[tuple[str, str, bytes]]]:
    """用 Pillow 执行 0-Token 本地垂直重叠切图，返回元信息与 PNG 分段字节列表。"""
    with Image.open(img_path) as im:
        width, height = im.size
        is_long, windows = _compute_long_screenshot_windows(width, height)
        total = len(windows)
        if not is_long or total <= 1:
            buf = io.BytesIO()
            rgb_im = im.convert("RGB") if im.mode not in ("RGB", "RGBA") else im
            rgb_im.save(buf, format="PNG")
            return (
                {"width": width, "height": height, "is_long_screenshot": False, "segment_count": 1},
                [(img_path.name, "image/png", buf.getvalue())],
            )

        slices: list[tuple[str, str, bytes]] = []
        base_im = im.convert("RGB") if im.mode not in ("RGB", "RGBA") else im
        for idx, (top, bottom) in enumerate(windows, start=1):
            crop = base_im.crop((0, top, width, bottom))
            buf = io.BytesIO()
            crop.save(buf, format="PNG", optimize=True)
            slices.append((f"长截图第 {idx}/{total} 段", "image/png", buf.getvalue()))
            crop.close()
        return (
            {
                "width": int(width),
                "height": int(height),
                "is_long_screenshot": True,
                "segment_count": total,
            },
            slices,
        )


def _norm_line_for_overlap(line: str) -> str:
    return "".join(line.strip().lower().split())


def merge_long_screenshot_texts(segment_texts: list[str]) -> tuple[str, int]:
    """按序无损拼合长截图分段识别文本，自动去重接缝重叠行，返回 (拼合正文, 去重行数)。"""
    merged_lines: list[str] = []
    dedup_count = 0
    for seg_text in segment_texts:
        cleaned_lines = [ln.rstrip() for ln in str(seg_text or "").splitlines()]
        while cleaned_lines and not cleaned_lines[0].strip():
            cleaned_lines.pop(0)
        while cleaned_lines and not cleaned_lines[-1].strip():
            cleaned_lines.pop()
        if not cleaned_lines:
            continue

        if not merged_lines:
            merged_lines.extend(cleaned_lines)
            continue

        tail_nonempty = [(idx, ln) for idx, ln in enumerate(merged_lines) if ln.strip()][-6:]
        head_nonempty = [(idx, ln) for idx, ln in enumerate(cleaned_lines) if ln.strip()][:6]

        overlap_drop_until = 0
        max_k = min(len(tail_nonempty), len(head_nonempty))
        for k in range(max_k, 0, -1):
            tail_slice = [_norm_line_for_overlap(ln) for _, ln in tail_nonempty[-k:]]
            head_slice = [_norm_line_for_overlap(ln) for _, ln in head_nonempty[:k]]
            if not all(tail_slice) or not all(head_slice):
                continue
            matched = True
            for t_norm, h_norm in zip(tail_slice, head_slice, strict=True):
                if t_norm == h_norm:
                    continue
                ratio = difflib.SequenceMatcher(None, t_norm, h_norm).ratio()
                if ratio < 0.86:
                    matched = False
                    break
            if matched:
                overlap_drop_until = head_nonempty[k - 1][0] + 1
                dedup_count += k
                break

        appended = cleaned_lines[overlap_drop_until:]
        if appended:
            if merged_lines and merged_lines[-1].strip():
                merged_lines.append("")
            merged_lines.extend(appended)

    return "\n".join(merged_lines).strip(), dedup_count


def _read_host_available_ram_gb() -> float | None:
    """跨平台只读探测宿主机或容器可见可用内存（GB）。"""
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        try:
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("MemAvailable:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return round(int(parts[1]) / (1024 * 1024), 2)
        except OSError:
            pass

    if sys.platform == "win32":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_uint32),
                    ("dwMemoryLoad", ctypes.c_uint32),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return round(stat.ullAvailPhys / (1024**3), 2)
        except (OSError, AttributeError, ValueError) as exc:
            logging.getLogger(__name__).debug("Windows 内存探针读取失败: %s", exc)
    return None


def _detect_image_mime(raw_bytes: bytes, fallback: str = "image/png") -> str:
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp"
    if fallback.startswith("image/"):
        return fallback
    return "image/png"


class MultimodalParser(ParserProtocol):
    """第 1 段管线实现：支持先估后审、扫描件识别、VLM 多模态、Office/PDF、SSRF 安全抓取与手工补录。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        settings: Settings,
        finops: FinOpsGateway,
        onebot: OneBotV11Adapter | None = None,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        dns_resolver: Callable[..., Any] | None = None,
        registry: Any | None = None,
        memory_probe: Callable[[], float | None] | None = None,
        asr_router: Any | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.finops = finops
        self.onebot = onebot
        self._http_client_factory = http_client_factory
        self._registry = registry
        self._memory_probe = memory_probe or _read_host_available_ram_gb
        self.asr_router = asr_router
        self._default_extractors: list[PlatformExtractorProtocol] = build_default_platform_extractors()
        self._url_fetcher = SafeUrlFetcher(
            settings=settings,
            http_client_factory=http_client_factory,
            dns_resolver=dns_resolver,
        )

    def _resolve_platform_extractor(self, url: str) -> PlatformExtractorProtocol:
        if self._registry is not None:
            resolved = self._registry.resolve_platform_extractor(url)
            if resolved is not None:
                return resolved
        for ext in self._default_extractors:
            if ext.platform_code != "generic" and ext.matches(url):
                return ext
        return self._default_extractors[-1]

    def _inspect_vlm_provider_route(self) -> tuple[bool, bool, str]:
        """检查启用的 VLM Provider 是否指向本地 Ollama 以及可用 Key 状态。"""
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    "SELECT id, display_name, base_url, api_key_env_var "
                    "FROM model_providers WHERE tier = 'VLM' AND is_enabled = 1 "
                    "ORDER BY priority ASC"
                )
            ).mappings().all()
        if not rows:
            return False, False, "未启用任何 VLM 视觉模型"
        primary = rows[0]
        is_local = is_local_or_lan_base_url(str(primary["base_url"] or ""))
        return is_local, True, str(primary["display_name"] or primary["id"])

    def _build_host_vlm_memory_warning(self) -> str:
        is_local, has_vlm, pname = self._inspect_vlm_provider_route()
        if not has_vlm:
            return "当前未启用 VLM Provider，请在 FinOps 模型台配置云端或本机 Ollama 视觉模型"
        avail_gb = self._memory_probe()
        if is_local and avail_gb is not None and avail_gb < _HOST_FREE_RAM_WARN_GB:
            return (
                f"⚠️ 宿主机当前可用内存仅 {avail_gb:.2f}GB（< 4.0GB 预警线），"
                f"本地视觉模型（{pname}）存在高内存卡顿风险，建议优先切换云端轻量 VLM API"
            )
        if is_local:
            return f"当前主用本地视觉模型（{pname}），运行于宿主机并自动绕过 HTTP_PROXY"
        return ""

    def _get_attachment(self, att_id: str) -> dict[str, Any]:
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM raw_attachments WHERE id = :id"),
                {"id": att_id},
            ).mappings().first()
        if row is None:
            raise ValueError(f"未找到原始附件记录: {att_id}")
        return dict(row)

    def _get_vlm_pricing(self) -> tuple[float, float]:
        with self.core_db.session() as session:
            row = session.execute(
                text(
                    "SELECT input_price_per_1m_cny, output_price_per_1m_cny "
                    "FROM model_providers WHERE tier = 'VLM' AND is_enabled = 1 "
                    "ORDER BY priority ASC LIMIT 1"
                )
            ).mappings().first()
        if row is None:
            return 0.0, 0.0
        return float(row["input_price_per_1m_cny"]), float(row["output_price_per_1m_cny"])

    def _resolve_parser_kind(self, att: dict[str, Any]) -> tuple[str, str]:
        att_type = str(att["attachment_type"])
        if att_type == "AUDIO_PLACEHOLDER":
            if self.asr_router is not None:
                return "audio_asr", ""
            return "unsupported", "语音 ASR 路由器尚未挂载，暂仅存元数据占位"
        if att_type == "VIDEO_PLACEHOLDER":
            return "unsupported", "短视频暂仅存元数据占位，V2.0 不做长视频全量抽帧转写"
        if att_type == "FORWARD_BUNDLE":
            return "forward_bundle", ""
        if att_type in ("LINK", "JSON_CARD"):
            return "web_link", ""
        if att_type == "IMAGE":
            return "image_vlm", ""

        candidate_name = str(att.get("local_rel_path") or att.get("original_filename") or "")
        ext = Path(candidate_name).suffix.lower()
        if ext == ".pdf":
            return "pdf", ""
        if ext == ".docx":
            return "docx", ""
        if ext == ".pptx":
            return "pptx", ""
        if ext == ".doc":
            return "unsupported", "暂不支持旧版二进制 .doc 格式，请转为 .docx 或 PDF 后上传"
        if ext == ".ppt":
            return "unsupported", "暂不支持旧版二进制 .ppt 格式，请转为 .pptx 或 PDF 后上传"
        if ext in _EXCEL_EXTENSIONS:
            return "xlsx", ""
        if ext in _TEXT_EXTENSIONS:
            return "plain_text", ""
        return "unsupported", f"暂不支持自动解析该文件扩展名: {ext or '未知'}"

    def _abs_local_path(self, att: dict[str, Any]) -> Path | None:
        rel = str(att.get("local_rel_path") or "").strip()
        if not rel:
            return None
        base_dir = self.settings.raw_attachments_dir.resolve()
        candidate = (base_dir / rel).resolve()
        if base_dir not in candidate.parents and candidate != base_dir:
            raise UnsafeUrlError("附件相对路径越界")
        return candidate if candidate.is_file() else None

    def estimate(self, att_id: str) -> ParseEstimate:
        """纯本地 0-Token 测算扫描件页数占比、VLM 需求与预估费用。"""
        att = self._get_attachment(att_id)
        parser_kind, warn_msg = self._resolve_parser_kind(att)
        norm_url = str(att.get("normalized_url") or "")
        requires_download = (
            norm_url.startswith("qqgroupfile://")
            and att.get("local_rel_path") is None
            and parser_kind != "unsupported"
        )
        local_path = self._abs_local_path(att)

        is_scanned = False
        scanned_ratio = 0.0
        page_count = 0
        requires_vlm = False
        est_tokens = 0
        est_cost = 0.0
        is_long_screenshot = False
        segment_count = 1
        img_width = 0
        img_height = 0
        platform_code = ""
        host_mem_warn = ""
        est_duration_sec = 0.0
        asr_route = ""

        if parser_kind == "unsupported":
            can_parse = False
        elif parser_kind == "audio_asr":
            if local_path is None:
                can_parse = False
                warn_msg = "QQ 语音尚未下载或仅保留元数据占位，请确认语音文件已落盘后再试"
            else:
                asr_est = self.asr_router.estimate_audio(att=att, local_path=local_path)
                can_parse = bool(asr_est.get("can_parse"))
                est_tokens = int(asr_est.get("estimated_tokens") or 0)
                est_cost = float(asr_est.get("estimated_cost_cny") or 0.0)
                est_duration_sec = float(asr_est.get("estimated_duration_sec") or 0.0)
                asr_route = str(asr_est.get("selected_route") or "")
                warn_msg = str(asr_est.get("warning") or "")
        elif parser_kind == "image_vlm":
            can_parse = local_path is not None or requires_download
            requires_vlm = True
            host_mem_warn = self._build_host_vlm_memory_warning()
            if local_path is not None:
                try:
                    metrics = _inspect_image_metrics_sync(local_path)
                    img_width = int(metrics["width"])
                    img_height = int(metrics["height"])
                    is_long_screenshot = bool(metrics["is_long_screenshot"])
                    segment_count = int(metrics["segment_count"])
                except (OSError, UnidentifiedImageError, ValueError) as exc:
                    logging.getLogger(__name__).debug("图片尺寸预检回退单图: %s", exc)
                    segment_count = 1
            est_tokens = segment_count * 1400
            if local_path is None and not requires_download:
                warn_msg = "图片尚未下载落盘，无法执行解析"
            elif is_long_screenshot:
                warn_msg = (
                    f"检测到长截图（{img_width}x{img_height}px），将 0-Token 本地重叠切分为 "
                    f"{segment_count} 段逐段识别并拼合"
                )
            if host_mem_warn:
                warn_msg = f"{warn_msg}；{host_mem_warn}" if warn_msg else host_mem_warn
        elif parser_kind == "web_link":
            can_parse = True
            if norm_url:
                platform_code, platform_label = detect_platform(url=norm_url)
                if platform_code in ("douyin", "xiaohongshu"):
                    warn_msg = (
                        f"{platform_label}采用分级摘要抽取（优先提取文案/标题/标签/封面），"
                        "若遇登录墙将无损转入「手工粘贴 / 长截图补录」"
                    )
        elif parser_kind == "pdf":
            if local_path is not None:
                page_count, _scanned_cnt, scanned_ratio, is_scanned = _detect_pdf_scan_metrics(
                    local_path
                )
                can_parse = page_count > 0
                if is_scanned:
                    requires_vlm = True
                    host_mem_warn = self._build_host_vlm_memory_warning()
                    vlm_pages = min(page_count, 10)
                    est_tokens = vlm_pages * 1400
                    warn_msg = (
                        f"检测到扫描件页占比 {scanned_ratio:.0%}（共 {page_count} 页），"
                        "批准后将按受控页数上限调用 VLM 识别"
                    )
                    if host_mem_warn:
                        warn_msg = f"{warn_msg}；{host_mem_warn}"
            else:
                can_parse = requires_download
                if not requires_download:
                    warn_msg = "PDF 本地文件缺失，请重新上传"
        else:
            if parser_kind in ("docx", "pptx", "xlsx", "plain_text") and local_path is None and not requires_download:
                can_parse = False
                warn_msg = "本地附件文件缺失，无法读取"
            else:
                can_parse = True

        if requires_vlm and est_tokens > 0:
            in_p, out_p = self._get_vlm_pricing()
            est_cost = round((est_tokens * 0.75 * in_p + est_tokens * 0.25 * out_p) / 1_000_000.0, 6)

        now_iso = now_cst_iso()
        current_status = str(att["parse_status"])
        next_status = current_status if current_status in ("PARSED", "MANUAL_PASTED") else "ESTIMATED"
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    UPDATE raw_attachments
                    SET parse_status = :pst,
                        is_scanned_pdf = :scanned,
                        scanned_page_ratio = :ratio,
                        estimated_tokens = :toks,
                        estimated_cost_cny = :cost,
                        updated_at = :now_iso
                    WHERE id = :id
                    """
                ),
                {
                    "pst": next_status,
                    "scanned": 1 if is_scanned else 0,
                    "ratio": float(scanned_ratio),
                    "toks": int(est_tokens),
                    "cost": float(est_cost),
                    "now_iso": now_iso,
                    "id": att_id,
                },
            )

        return ParseEstimate(
            att_id=att_id,
            can_parse=can_parse,
            parser_kind=parser_kind,
            is_scanned_pdf=is_scanned,
            scanned_page_ratio=scanned_ratio,
            page_count=page_count,
            requires_vlm=requires_vlm,
            requires_download=requires_download,
            estimated_tokens=est_tokens,
            estimated_cost_cny=est_cost,
            warning=warn_msg,
            is_long_screenshot=is_long_screenshot,
            segment_count=segment_count,
            image_width=img_width,
            image_height=img_height,
            platform=platform_code,
            host_memory_warning=host_mem_warn,
            estimated_duration_sec=est_duration_sec,
            asr_route=asr_route,
        )

    async def parse(
        self,
        att_id: str,
        *,
        approved: bool,
        max_vlm_pages: int = 10,
        force: bool = False,
    ) -> ParseOutput:
        """严格要求 approved=True 的多模态与文档解析入口；遇反爬落盘 ANTI_CRAWL_FAILED。"""
        if not approved:
            raise ApprovalRequiredError(
                "必须先经人工确认费用预估并传入 approved=True，严禁未经批准自动解析附件"
            )

        att = self._get_attachment(att_id)
        if not force and att["parse_status"] in ("PARSED", "MANUAL_PASTED") and att.get("extracted_text_md"):
            return ParseOutput(
                att_id=att_id,
                parse_status=str(att["parse_status"]),
                extracted_text_md=str(att["extracted_text_md"]),
                metadata={"cached": True},
            )

        parser_kind, warn_msg = self._resolve_parser_kind(att)
        if parser_kind == "unsupported":
            raise UnsupportedFormatError(warn_msg or "暂不支持该附件类型")

        self._set_parse_status(att_id, "PARSING", parse_error=None)
        try:
            att = await self._ensure_local_file_if_group_file(att)
            extracted_md, meta, billing = await self._dispatch_parse(
                att=att,
                parser_kind=parser_kind,
                max_vlm_pages=max_vlm_pages,
            )
            now_iso = now_cst_iso()
            with self.core_db.session() as session:
                session.execute(
                    text(
                        """
                        UPDATE raw_attachments
                        SET parse_status = 'PARSED',
                            extracted_text_md = :md,
                            is_scanned_pdf = :scanned,
                            scanned_page_ratio = :ratio,
                            parse_error = NULL,
                            updated_at = :now_iso
                        WHERE id = :id
                        """
                    ),
                    {
                        "md": extracted_md,
                        "scanned": 1 if meta.get("is_scanned_pdf") else 0,
                        "ratio": float(meta.get("scanned_page_ratio", att.get("scanned_page_ratio") or 0.0)),
                        "now_iso": now_iso,
                        "id": att_id,
                    },
                )
            return ParseOutput(
                att_id=att_id,
                parse_status="PARSED",
                extracted_text_md=extracted_md,
                metadata=meta,
                billing=billing,
            )
        except AntiCrawlError as exc:
            self._set_parse_status(att_id, "ANTI_CRAWL_FAILED", parse_error=str(exc))
            raise
        except Exception as exc:
            self._set_parse_status(att_id, "ESTIMATED", parse_error=str(exc))
            raise

    def _set_parse_status(self, att_id: str, parse_status: str, *, parse_error: str | None) -> None:
        with self.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE raw_attachments SET parse_status = :pst, parse_error = :err, updated_at = :ts "
                    "WHERE id = :id"
                ),
                {"pst": parse_status, "err": parse_error, "ts": now_cst_iso(), "id": att_id},
            )

    async def _ensure_local_file_if_group_file(self, att: dict[str, Any]) -> dict[str, Any]:
        if self._abs_local_path(att) is not None:
            return att
        norm_url = str(att.get("normalized_url") or "")
        if not norm_url.startswith("qqgroupfile://"):
            return att
        if not self.onebot or not self.onebot.connected:
            raise RuntimeError("OneBot 未连接，无法拉取存量群文件下载链接")

        path_part = norm_url[len("qqgroupfile://") :]
        group_id, _, file_id = path_part.partition("/")
        if not group_id or not file_id:
            raise RuntimeError(f"非法的存量群文件标识: {norm_url}")

        dl_url = await self.onebot.get_group_file_url(group_id, file_id)
        if not dl_url:
            raise RuntimeError("协议端未返回群文件下载链接")

        client_cm = (
            self._http_client_factory()
            if self._http_client_factory is not None
            else httpx.AsyncClient(
                timeout=httpx.Timeout(30.0, connect=10.0),
                follow_redirects=True,
                proxy=self.settings.http_proxy.strip() or None,
            )
        )
        async with client_cm as client, client.stream("GET", dl_url) as resp:
            resp.raise_for_status()
            save_res = await stream_save_bytes_to_vault(
                resp.aiter_bytes(65536),
                str(att.get("original_filename") or "group_file.bin"),
                self.settings.raw_attachments_dir,
                self.settings.max_attachment_bytes,
            )
        if save_res.status == "SKIPPED_TOO_LARGE":
            raise ValueError(f"群文件超出 {self.settings.max_attachment_mb}MB 下载限制")

        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    UPDATE raw_attachments
                    SET download_status = 'DOWNLOADED',
                        sha256_hash = :sha,
                        file_size_bytes = :sz,
                        local_rel_path = :rel,
                        updated_at = :ts
                    WHERE id = :id
                    """
                ),
                {
                    "sha": save_res.sha256_hash,
                    "sz": save_res.size_bytes,
                    "rel": save_res.local_rel_path,
                    "ts": now_cst_iso(),
                    "id": att["id"],
                },
            )
        return self._get_attachment(str(att["id"]))

    async def _dispatch_parse(
        self,
        *,
        att: dict[str, Any],
        parser_kind: str,
        max_vlm_pages: int,
    ) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
        att_id = str(att["id"])
        group_id = str(att.get("group_id") or "")

        if parser_kind == "forward_bundle":
            existing_md = str(att.get("extracted_text_md") or "").strip()
            if not existing_md:
                raise RuntimeError("合并转发暂未包含展开正文，请确认协议端拉取结果")
            return existing_md, {"parser_kind": "forward_bundle"}, None

        if parser_kind == "web_link":
            target_url = str(att.get("normalized_url") or "").strip()
            if not target_url:
                existing_md = str(att.get("extracted_text_md") or "").strip()
                if existing_md:
                    return existing_md, {"parser_kind": "card_summary"}, None
                raise AntiCrawlError("缺少有效网页 URL")
            return await self._parse_web_url(target_url)

        local_path = self._abs_local_path(att)
        if local_path is None:
            raise FileNotFoundError(f"附件本地文件不存在: {att_id}")

        if parser_kind == "plain_text":
            raw_bytes = await asyncio.to_thread(local_path.read_bytes)
            try:
                text_val = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                text_val = raw_bytes.decode("gb18030", errors="replace")
            return text_val.strip(), {"parser_kind": "plain_text"}, None

        if parser_kind == "audio_asr":
            if self.asr_router is None:
                raise UnsupportedFormatError("语音 ASR 路由器尚未挂载")
            asr_res = await self.asr_router.transcribe(att=att, local_path=local_path)
            route_lbl = "宿主机本地 ASR（绕代理 0-Token）" if asr_res.backend_kind == "local" else f"云端轻量 ASR（{asr_res.engine_name}）"
            md_val = "\n".join(
                [
                    f"# 语音转写记录 · {att.get('original_filename') or 'voice'}",
                    "",
                    f"- 转写路线：{route_lbl}",
                    f"- 密级：{att.get('visibility_scope') or 'PUBLIC_GROUP'}",
                    f"- 预估时长：{asr_res.duration_sec:.1f}s",
                    f"- 音频预处理：{asr_res.preprocess_note or ('WAV 16kHz' if asr_res.preprocessed_wav else '直传原音频')}",
                    "",
                    "## 转写正文",
                    asr_res.text,
                ]
            ).strip()
            return (
                md_val,
                {
                    "parser_kind": "audio_asr",
                    "backend_kind": asr_res.backend_kind,
                    "engine_name": asr_res.engine_name,
                    "duration_sec": asr_res.duration_sec,
                    "preprocessed_wav": asr_res.preprocessed_wav,
                    "preprocess_note": asr_res.preprocess_note,
                },
                asr_res.billing,
            )

        if parser_kind == "docx":
            md_val = await asyncio.to_thread(_extract_docx_sync, local_path)
            return md_val, {"parser_kind": "docx"}, None

        if parser_kind == "pptx":
            md_val = await asyncio.to_thread(_extract_pptx_sync, local_path)
            return md_val, {"parser_kind": "pptx"}, None

        if parser_kind == "xlsx":
            md_val = await asyncio.to_thread(_extract_xlsx_sync, local_path)
            return md_val, {"parser_kind": "xlsx"}, None

        if parser_kind == "pdf":
            total_pages, _sc, ratio, is_scanned = await asyncio.to_thread(
                _detect_pdf_scan_metrics, local_path
            )
            if not is_scanned:
                md_val = await asyncio.to_thread(_extract_pdf_text_sync, local_path)
                return (
                    md_val,
                    {"parser_kind": "pdf_text", "page_count": total_pages, "is_scanned_pdf": False, "scanned_page_ratio": ratio},
                    None,
                )
            rendered_pages = await asyncio.to_thread(
                _render_pdf_pages_png_sync, local_path, max_vlm_pages
            )
            md_val, billing = await self._call_vlm_on_images(
                images=[(f"第 {pno} 页", "image/png", png_bytes) for pno, png_bytes in rendered_pages],
                group_id=group_id,
            )
            return (
                md_val,
                {
                    "parser_kind": "pdf_vlm",
                    "page_count": total_pages,
                    "parsed_pages": len(rendered_pages),
                    "is_scanned_pdf": True,
                    "scanned_page_ratio": ratio,
                },
                billing,
            )

        if parser_kind == "image_vlm":
            file_size = (await asyncio.to_thread(local_path.stat)).st_size
            if file_size > 20 * 1024 * 1024:
                raise ValueError("单张图片超过 20MB VLM 解析限制")
            mem_warn = self._build_host_vlm_memory_warning()
            raw_bytes = await asyncio.to_thread(local_path.read_bytes)
            mime = _detect_image_mime(raw_bytes, str(att.get("mime_type") or "image/png"))
            try:
                img_meta, slices = await asyncio.to_thread(_slice_long_screenshot_sync, local_path)
            except (OSError, UnidentifiedImageError, ValueError) as exc:
                logging.getLogger(__name__).debug("长截图切图回退原图: %s", exc)
                img_meta = {"is_long_screenshot": False, "segment_count": 1, "width": 0, "height": 0}
                slices = [(str(att.get("original_filename") or "image"), mime, raw_bytes)]

            if img_meta.get("is_long_screenshot") and len(slices) > 1:
                md_val, billing, dedup_lines = await self._call_vlm_on_long_screenshot(
                    slices=slices,
                    group_id=group_id,
                )
                return (
                    md_val,
                    {
                        "parser_kind": "image_vlm",
                        "is_long_screenshot": True,
                        "segment_count": len(slices),
                        "image_width": img_meta["width"],
                        "image_height": img_meta["height"],
                        "deduped_seam_lines": dedup_lines,
                        "host_memory_warning": mem_warn,
                    },
                    billing,
                )

            md_val, billing = await self._call_vlm_on_images(
                images=[(str(att.get("original_filename") or "image"), mime, raw_bytes)],
                group_id=group_id,
            )
            return (
                md_val,
                {
                    "parser_kind": "image_vlm",
                    "is_long_screenshot": False,
                    "segment_count": 1,
                    "image_width": img_meta.get("width", 0),
                    "image_height": img_meta.get("height", 0),
                    "host_memory_warning": mem_warn,
                },
                billing,
            )

        raise UnsupportedFormatError(f"未实现的解析器类型: {parser_kind}")

    async def _parse_web_url(self, target_url: str) -> tuple[str, dict[str, Any], None]:
        final_url, html_text = await self._url_fetcher.fetch_html(target_url)
        extractor = self._resolve_platform_extractor(final_url)
        res = await asyncio.to_thread(extractor.extract, final_url, html_text)
        return (
            res.content_md,
            {
                "parser_kind": "web_link",
                "final_url": final_url,
                "title": res.title,
                "platform": res.platform,
                "platform_label": res.platform_label,
                "author": res.author,
                "cover_url": res.cover_url,
                "tags": res.tags,
            },
            None,
        )

    async def _call_vlm_on_long_screenshot(
        self,
        *,
        slices: list[tuple[str, str, bytes]],
        group_id: str,
    ) -> tuple[str, dict[str, Any], int]:
        """逐段调用 VLM 识别长截图重叠切片，并本地无损去重拼合正文。"""
        raw_segments, agg_billing = await self._invoke_vlm_segments(
            images=slices,
            group_id=group_id,
            prompt_text=(
                "这是长截图的其中一个重叠分段，请逐字准确提取图片中的全部文字与结构要点（不要总结省略，"
                "不要编造未出现内容，直接按原阅读顺序输出纯净文本/Markdown）。"
            ),
        )
        merged_md, dedup_lines = merge_long_screenshot_texts(raw_segments)
        return merged_md, agg_billing, dedup_lines

    async def _invoke_vlm_segments(
        self,
        *,
        images: list[tuple[str, str, bytes]],
        group_id: str,
        prompt_text: str | None = None,
    ) -> tuple[list[str], dict[str, Any]]:
        raw_texts: list[str] = []
        agg_billing: dict[str, Any] = {"calls": 0, "total_tokens": 0, "cost_cny": 0.0}
        for label, mime, img_bytes in images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            instruction = prompt_text or (
                f"请准确提取并整理这张图片/文档页面（{label}）中的文字、关键图表与核心信息，"
                "使用清晰的中文 Markdown 输出，不要编造未出现的内容。"
            )
            messages = [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": instruction},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                    ],
                }
            ]
            resp = await self.finops.call_chat(
                tier="VLM",
                module_name="MULTIMODAL_PARSE",
                messages=messages,
                group_id=group_id,
                temperature=0.1,
            )
            billing = resp.get("billing") or {}
            agg_billing["calls"] += 1
            agg_billing["total_tokens"] += int(billing.get("total_tokens") or 0)
            agg_billing["cost_cny"] = round(
                agg_billing["cost_cny"] + float(billing.get("cost_cny") or 0.0), 6
            )
            choices = resp.get("data", {}).get("choices") or []
            reply_text = ""
            if choices and isinstance(choices[0], dict):
                reply_text = str((choices[0].get("message") or {}).get("content", "")).strip()
            raw_texts.append(reply_text)
        return raw_texts, agg_billing

    async def _call_vlm_on_images(
        self,
        *,
        images: list[tuple[str, str, bytes]],
        group_id: str,
    ) -> tuple[str, dict[str, Any]]:
        """逐图/逐页调用 VLM 识别并合并账单，防止多页一次触发单次 Token 上限。"""
        raw_texts, agg_billing = await self._invoke_vlm_segments(images=images, group_id=group_id)
        sections: list[str] = []
        for (label, _, _), reply_text in zip(images, raw_texts, strict=True):
            if reply_text:
                sections.append(f"### {label}\n\n{reply_text}")
        return "\n\n".join(sections).strip(), agg_billing

    def manual_paste(self, att_id: str, pasted_text_md: str) -> ParseOutput:
        """0-Token 防爬手工粘贴补录正文，无缝衔接后续清洗切片流水线。"""
        cleaned = pasted_text_md.strip()
        if not cleaned:
            raise ValueError("手工补录正文不能为空")
        self._get_attachment(att_id)
        now_iso = now_cst_iso()
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    UPDATE raw_attachments
                    SET parse_status = 'MANUAL_PASTED',
                        extracted_text_md = :md,
                        parse_error = NULL,
                        updated_at = :now_iso
                    WHERE id = :id
                    """
                ),
                {"md": cleaned, "now_iso": now_iso, "id": att_id},
            )
        return ParseOutput(
            att_id=att_id,
            parse_status="MANUAL_PASTED",
            extracted_text_md=cleaned,
            metadata={"manual_pasted": True},
        )
