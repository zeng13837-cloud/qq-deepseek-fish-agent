"""0-Token GitHub 开源项目推荐 MD 双层交叉计数与拆解引擎（AST 严禁 import LLM / HTTP）。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.pipeline.card_unpacker import normalize_url

_FRONTMATTER_RE = re.compile(r"\A---\s*\n.*?\n---\s*(?:\n|$)", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_URL_RE = re.compile(r"https?://[^\s<>\"'\]）)]+", re.IGNORECASE)
_REPO_URL_RE = re.compile(
    r"^https?://(?:www\.)?(github\.com|gitee\.com|huggingface\.co|gitlab\.com)/([^/\s?#]+)/([^/\s?#]+)",
    re.IGNORECASE,
)
_ATTR_PREFIX_RE = re.compile(
    r"^(?:\*{0,2})(?:链接|地址|仓库|官网|url|repo|repository|用途|核心用途|简介|描述|说明|"
    r"场景|适用场景|技术栈|栈|stack|tags?|标签|评级|价值评级|状态|跟进状态)(?:\*{0,2})\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)
_BADGE_HOST_KEYWORDS = ("img.shields.io", "shields.io", "badge.fury.io", "travis-ci.", "codecov.io")
_IMAGE_EXT_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico")
_HASHTAG_RE = re.compile(r"#([\w\u4e00-\u9fff+-]{1,32})")
_BACKTICK_TECH_RE = re.compile(r"`([A-Za-z0-9_.+#/-]{2,28})`")

_KNOWN_TECH_KEYWORDS = (
    "Python",
    "TypeScript",
    "JavaScript",
    "React",
    "Vue",
    "FastAPI",
    "Next.js",
    "Rust",
    "Go",
    "Docker",
    "SQLite",
    "PostgreSQL",
    "PyTorch",
    "RAG",
    "Agent",
    "LLM",
    "MCP",
    "Ollama",
    "vLLM",
    "LangChain",
    "Playwright",
)


@dataclass(frozen=True)
class GitHubMdCandidate:
    """单条 GitHub 开源项目候选记录（0-Token 确定性提取）。"""

    index: int
    repo_name: str
    repo_url: str
    canonical_repo_key: str
    has_repo_url: bool
    needs_url_attention: bool
    core_purpose: str
    category: str
    use_cases: list[str] = field(default_factory=list)
    tech_stack: list[str] = field(default_factory=list)
    value_rating: str = "MEDIUM"
    follow_status: str = "#待调研"
    source_line: int = 1
    raw_snippet: str = ""
    extract_source: str = "STRUCTURAL"
    warning: str = ""


def canonicalize_repo_url(raw_url: str) -> tuple[str, str, bool]:
    """规范化仓库/官网 URL，返回 (标准URL, 去重Key, 是否为标准开源仓库链接)。"""
    cleaned = str(raw_url or "").strip().rstrip(".,;:!?，。；：！？)")
    if not cleaned:
        return "", "", False

    m = _REPO_URL_RE.match(cleaned)
    if m:
        host = m.group(1).lower()
        owner = m.group(2)
        repo = m.group(3)
        repo = repo.removesuffix(".git")
        # 过滤 github.com/topics/xxx 或 github.com/orgs/xxx 等非具体仓库目录页
        if host == "github.com" and owner.lower() in {"topics", "explore", "trending", "features", "settings"}:
            norm = normalize_url(cleaned)
            return norm, norm, False
        std_url = f"https://{host}/{owner}/{repo}"
        canon_key = f"{host}/{owner.lower()}/{repo.lower()}"
        return std_url, canon_key, True

    parsed = urlsplit(cleaned)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        norm = normalize_url(urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, "")))
        return norm, norm, False
    return "", "", False


def _is_ignored_asset_url(url: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if any(b in host for b in _BADGE_HOST_KEYWORDS):
        return True
    return any(path.endswith(ext) for ext in _IMAGE_EXT_SUFFIXES)


def _strip_markdown_inline(text_val: str) -> str:
    txt = _MD_LINK_RE.sub(r"\1", text_val)
    txt = txt.replace("**", "").replace("__", "").replace("`", "")
    return txt.strip()


def _infer_tech_stack(text_val: str) -> list[str]:
    found: list[str] = []
    lowered = text_val.lower()
    for kw in _KNOWN_TECH_KEYWORDS:
        if kw.lower() in lowered and kw not in found:
            found.append(kw)
    for bt in _BACKTICK_TECH_RE.findall(text_val):
        if bt not in found and len(found) < 8:
            found.append(bt)
    return found[:8]


def _extract_urls_in_fragment(text_val: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for _, href in _MD_LINK_RE.findall(text_val):
        if not _is_ignored_asset_url(href):
            norm = normalize_url(href)
            if norm not in seen:
                seen.add(norm)
                urls.append(href.strip())
    for raw in _URL_RE.findall(text_val):
        cleaned = raw.rstrip(".,;:!?，。；：！？)")
        if _is_ignored_asset_url(cleaned):
            continue
        norm = normalize_url(cleaned)
        if norm not in seen:
            seen.add(norm)
            urls.append(cleaned)
    return urls


def _pick_best_url(urls: list[str]) -> tuple[str, str, bool]:
    best_std = ""
    best_key = ""
    for u in urls:
        std, key, is_repo = canonicalize_repo_url(u)
        if is_repo:
            return std, key, True
        if std and not best_std:
            best_std, best_key = std, key
    return best_std, best_key, False


def _derive_repo_name(raw_title: str, repo_url: str, canon_key: str) -> str:
    if canon_key and ("github.com/" in canon_key or "gitee.com/" in canon_key or "huggingface.co/" in canon_key or "gitlab.com/" in canon_key):
        parts = canon_key.split("/", 1)
        if len(parts) == 2 and parts[1]:
            # 保留 URL 原始大小写
            parsed_path = urlsplit(repo_url).path.strip("/")
            if parsed_path:
                return parsed_path
            return parts[1]
    cleaned = _strip_markdown_inline(raw_title)
    cleaned = re.sub(r"^\d+[.)、]\s*", "", cleaned).strip(" ：:-—–")
    cleaned = _URL_RE.sub("", cleaned).strip(" ：:-—–()（）")
    return cleaned[:100] or canon_key or "未命名开源项目"


def _split_name_and_purpose(raw_line: str) -> tuple[str, str]:
    m_link = _MD_LINK_RE.search(raw_line)
    if m_link:
        label = m_link.group(1).strip()
        rest = (raw_line[: m_link.start()] + raw_line[m_link.end() :]).strip()
        rest_clean = _strip_markdown_inline(rest).lstrip("：:-—–|· ")
        if label and "http" not in label.lower():
            return label, rest_clean

    cleaned = _strip_markdown_inline(raw_line)
    cleaned = re.sub(r"^\d+[.)、]\s*", "", cleaned).strip()
    for sep in ("：", ":", " — ", " - ", " – ", "｜", "|"):
        if sep in cleaned:
            left, right = cleaned.split(sep, 1)
            left_s = left.strip()
            right_s = right.strip()
            if left_s and right_s and len(left_s) <= 80:
                return left_s, right_s
    return cleaned[:80], cleaned


def _strip_frontmatter_and_code_blocks(md_text: str) -> list[tuple[int, str]]:
    """逐行扫描 Markdown，跳过 YAML Frontmatter 与代码块，保留真实行号。"""
    text_body = md_text
    fm_offset_lines = 0
    fm_match = _FRONTMATTER_RE.match(md_text)
    if fm_match:
        fm_offset_lines = fm_match.group(0).count("\n")
        text_body = md_text[fm_match.end() :]

    lines_out: list[tuple[int, str]] = []
    in_fence = False
    for idx, line in enumerate(text_body.splitlines(), start=1 + fm_offset_lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        lines_out.append((idx, line))
    return lines_out


def parse_github_markdown(md_text: str) -> dict[str, Any]:
    """0-Token 双层交叉计数解析 GitHub 开源推荐 Markdown 清单（严禁遗漏无链条目或重复 URL）。"""
    cleaned_md = str(md_text or "").strip()
    source_hash = hashlib.sha256(cleaned_md.encode("utf-8")).hexdigest()
    if not cleaned_md:
        return {
            "source_hash": source_hash,
            "structural_count": 0,
            "url_count": 0,
            "expected_count": 0,
            "missing_url_count": 0,
            "traffic_light": "RED",
            "items": [],
            "scanned_urls": [],
        }

    indexed_lines = _strip_frontmatter_and_code_blocks(cleaned_md)

    # 第一层（URL 扫描 N）：提取全部非徽章/非图片类链接
    scanned_urls: list[dict[str, Any]] = []
    seen_url_keys: set[str] = set()
    for lineno, line in indexed_lines:
        for u in _extract_urls_in_fragment(line):
            std_u, canon_k, is_repo = canonicalize_repo_url(u)
            if not canon_k or canon_k in seen_url_keys:
                continue
            seen_url_keys.add(canon_k)
            scanned_urls.append(
                {
                    "url": std_u,
                    "canonical_key": canon_k,
                    "is_repo_url": is_repo,
                    "line": lineno,
                    "context": _strip_markdown_inline(line)[:200],
                }
            )

    # 第二层（Markdown 结构化条目 M）：标题、列表项、表格行
    structural_entries: list[dict[str, Any]] = []
    heading_stack: dict[int, str] = {}
    current_heading_entry: dict[str, Any] | None = None
    in_table_header_seen = False

    def _current_category(max_level: int = 3) -> str:
        parts = [heading_stack[lv] for lv in sorted(heading_stack) if lv < max_level and heading_stack[lv]]
        return " / ".join(parts)

    def _flush_heading_entry() -> None:
        nonlocal current_heading_entry
        if current_heading_entry is not None:
            body_text = "\n".join(current_heading_entry["body_lines"]).strip()
            urls = _extract_urls_in_fragment(
                current_heading_entry["raw_title"] + "\n" + body_text
            )
            has_child_projects = current_heading_entry["has_child_projects"]
            # 若该标题只是分类容器且其下已有子项目列表，则不重复当成独立项目（除非标题本身带仓库 URL）
            if (not has_child_projects or bool(urls and _pick_best_url(urls)[2])) and (
                body_text or urls or current_heading_entry["level"] >= 3
            ):
                structural_entries.append(
                    {
                        "raw_title": current_heading_entry["raw_title"],
                        "body": body_text,
                        "category": current_heading_entry["category"],
                        "line": current_heading_entry["line"],
                        "urls": urls,
                        "attrs": current_heading_entry["attrs"],
                        "source": "HEADING",
                    }
                )
            current_heading_entry = None

    for lineno, line in indexed_lines:
        stripped = line.strip()
        if not stripped:
            in_table_header_seen = False
            continue

        h_match = _HEADING_RE.match(stripped)
        if h_match:
            in_table_header_seen = False
            _flush_heading_entry()
            level = len(h_match.group(1))
            raw_title = h_match.group(2).strip()
            clean_h = _strip_markdown_inline(raw_title)
            heading_stack[level] = clean_h
            for k in list(heading_stack.keys()):
                if k > level:
                    del heading_stack[k]

            if level >= 2:
                current_heading_entry = {
                    "level": level,
                    "raw_title": raw_title,
                    "category": _current_category(level),
                    "line": lineno,
                    "body_lines": [],
                    "attrs": {},
                    "has_child_projects": False,
                }
            continue

        # 表格解析
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells if c):
                in_table_header_seen = True
                continue
            if not in_table_header_seen:
                # 可能是表头行
                header_joined = "".join(cells)
                if any(k in header_joined for k in ("项目", "仓库", "名称", "Project", "Repo", "URL", "链接")):
                    in_table_header_seen = True
                    continue
            if current_heading_entry is not None:
                current_heading_entry["has_child_projects"] = True
            row_text = " ".join(cells)
            row_urls = _extract_urls_in_fragment(row_text)
            if len([c for c in cells if c]) >= 2 or row_urls:
                structural_entries.append(
                    {
                        "raw_title": cells[0] if cells else row_text,
                        "body": " | ".join(cells[1:]),
                        "category": _current_category(4),
                        "line": lineno,
                        "urls": row_urls,
                        "attrs": {},
                        "source": "TABLE",
                    }
                )
            continue

        in_table_header_seen = False
        b_match = _BULLET_RE.match(line)
        if b_match:
            bullet_body = b_match.group(1).strip()
            attr_match = _ATTR_PREFIX_RE.match(bullet_body)
            if current_heading_entry is not None and attr_match and not current_heading_entry["has_child_projects"]:
                current_heading_entry["body_lines"].append(bullet_body)
                current_heading_entry["attrs"][bullet_body.split(":", 1)[0].split("：", 1)[0].strip()] = (
                    attr_match.group(1).strip()
                )
                continue

            if current_heading_entry is not None:
                current_heading_entry["has_child_projects"] = True
            b_urls = _extract_urls_in_fragment(bullet_body)
            name_part, purpose_part = _split_name_and_purpose(bullet_body)
            structural_entries.append(
                {
                    "raw_title": name_part,
                    "body": purpose_part or bullet_body,
                    "category": _current_category(4),
                    "line": lineno,
                    "urls": b_urls,
                    "attrs": {},
                    "source": "BULLET",
                }
            )
            continue

        if current_heading_entry is not None:
            current_heading_entry["body_lines"].append(stripped)

    _flush_heading_entry()

    # 交叉对齐：组装标准候选项目，并用 URL 扫描结果兜底救援段落中的漏抓项目
    candidates: list[GitHubMdCandidate] = []
    claimed_keys: set[str] = set()
    seen_title_keys: set[str] = set()

    for entry in structural_entries:
        std_url, canon_key, is_repo = _pick_best_url(entry["urls"])
        if canon_key and canon_key in claimed_keys:
            continue
        repo_name = _derive_repo_name(entry["raw_title"], std_url, canon_key)
        title_norm_key = repo_name.lower()
        if not canon_key and title_norm_key in seen_title_keys:
            continue

        if canon_key:
            claimed_keys.add(canon_key)
        seen_title_keys.add(title_norm_key)

        combined_text = f"{entry['raw_title']} {entry['body']} {entry['category']}"
        tags = list(dict.fromkeys([*_infer_tech_stack(combined_text), *_HASHTAG_RE.findall(combined_text)]))
        use_cases = [entry["category"]] if entry["category"] else []
        purpose = _strip_markdown_inline(entry["body"])[:320] or repo_name

        has_repo = bool(is_repo or std_url)
        needs_attn = not is_repo
        warn = ""
        if not std_url:
            warn = "未检测到仓库或官网链接，请人工补链或按无链项目入库"
        elif not is_repo:
            warn = "仅检测到非标准仓库外链（非 GitHub/Gitee/HF），请核对是否补齐仓库地址"

        candidates.append(
            GitHubMdCandidate(
                index=len(candidates),
                repo_name=repo_name,
                repo_url=std_url,
                canonical_repo_key=canon_key or f"nolink:{title_norm_key}",
                has_repo_url=has_repo,
                needs_url_attention=needs_attn,
                core_purpose=purpose,
                category=entry["category"],
                use_cases=use_cases,
                tech_stack=tags[:8],
                value_rating="HIGH" if is_repo and len(purpose) > 30 else "MEDIUM",
                follow_status="#待调研",
                source_line=int(entry["line"]),
                raw_snippet=f"{entry['raw_title']}\n{entry['body']}".strip()[:600],
                extract_source=str(entry["source"]),
                warning=warn,
            )
        )

    # 零遗漏救援：任何出现在正文中却未被结构条目覆盖的开源仓库 URL 强制兜底补录
    for u_item in scanned_urls:
        canon_k = u_item["canonical_key"]
        if not u_item["is_repo_url"] or canon_k in claimed_keys:
            continue
        claimed_keys.add(canon_k)
        std_u = u_item["url"]
        repo_name = _derive_repo_name("", std_u, canon_k)
        ctx = u_item["context"]
        candidates.append(
            GitHubMdCandidate(
                index=len(candidates),
                repo_name=repo_name,
                repo_url=std_u,
                canonical_repo_key=canon_k,
                has_repo_url=True,
                needs_url_attention=False,
                core_purpose=ctx[:320] or repo_name,
                category="",
                use_cases=[],
                tech_stack=_infer_tech_stack(ctx),
                value_rating="MEDIUM",
                follow_status="#待调研",
                source_line=int(u_item["line"]),
                raw_snippet=ctx[:600],
                extract_source="URL_SCAN_RESCUE",
                warning="",
            )
        )

    structural_count = len(structural_entries)
    url_count = len([u for u in scanned_urls if u["is_repo_url"]]) or len(scanned_urls)
    expected_count = len(candidates)
    missing_url_count = sum(1 for c in candidates if c.needs_url_attention)

    if expected_count == 0:
        light = "RED"
    elif missing_url_count > 0:
        light = "AMBER"
    else:
        light = "GREEN"

    return {
        "source_hash": source_hash,
        "structural_count": structural_count,
        "url_count": url_count,
        "expected_count": expected_count,
        "missing_url_count": missing_url_count,
        "traffic_light": light,
        "items": [asdict(c) for c in candidates],
        "scanned_urls": scanned_urls,
    }
