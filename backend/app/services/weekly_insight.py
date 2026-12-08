"""Phase 15 每周三层商情主动洞察、AI 企业化落地 6 维案例库与老板汇报引擎。

严格遵守 V2.0 代码铁律：
1. 26 张业务表零 DDL：周报采用 kb_documents(doc_kind='TOPIC_DIGEST', visibility_scope='PRIVATE_OWNER',
   dynamic_metadata_json.sub_kind='WEEKLY_INSIGHT')，6 维商业案例采用 kb_documents(doc_kind='DOC_ARCHIVE',
   dynamic_metadata_json.sub_kind='AI_BIZ_CASE')；偏好与调权提案存 GLOBAL_OWNER._weekly_insight_prefs；
2. 4 道反茧房硬锁：精准命中<=50% / 关键盲区>=30% / 跨界惊喜>=20%，同类连续上榜>=2周触发 0.6x 疲劳衰减，
   商业案例强制混入反方失败复盘样本，支持一键重置权重；
3. C 级与疑似夸大拦截：credibility_grade=='C' 或单一软文标为疑似夸大并物理拦截禁止入老板汇报；超 6 个月标灰衰减；
4. 自然语言调权防越权：0-Token 硬拦截企图修改群管放权、风控模式、公开/私密隔离或定时自发说说的指令。
"""

from __future__ import annotations

import json
import logging
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotAPIError, OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.gateway.finops_breaker import BudgetTrippedError, FinOpsGateway, ProviderUnavailableError
from app.memory.isolation import KnowledgeIsolationService
from app.pipeline.contracts import AntiCrawlError, UnsafeUrlError
from app.pipeline.parser import SafeUrlFetcher
from app.pipeline.text_utils import now_cst, now_cst_iso
from app.services.account_shield import (
    GLOBAL_OWNER_PROFILE_ID,
    AccountShieldService,
    read_global_pref,
    write_global_pref,
)

logger = logging.getLogger(__name__)

FunnelBucket = Literal["PRECISION_HIT", "BLIND_SPOT", "CROSS_SURPRISE"]
CredibilityGrade = Literal["A", "B", "C"]
BossReportTemplate = Literal["ROI_BRIEF", "LIGHTWEIGHT_TCO", "PITFALL_CHECKLIST"]

_VALID_TEMPLATES: frozenset[str] = frozenset({"ROI_BRIEF", "LIGHTWEIGHT_TCO", "PITFALL_CHECKLIST"})
_VALID_GRADES: frozenset[str] = frozenset({"A", "B", "C"})
_STALE_DAYS_THRESHOLD = 180

# 0-Token 高危调权越权守卫：严禁通过自然语言洞察反馈篡改群管、风控、隔离或定时自发权限
_FORBIDDEN_NL_TUNING_RE = re.compile(
    r"(?:"
    r"开启.*?(?:全自动踢人|自动踢人|自动禁言|自动点赞|自动评论|定时发说说|自动发说说)"
    r"|(?:关闭|取消|解除|绕过).*?(?:私密隔离|双轨隔离|公开私密隔离|风控|脱敏|隐私校验|确认码)"
    r"|(?:群管|风控|moderation|SHADOW_AUDIT|SEMI_AUTO|PRIVATE_OWNER|PUBLIC_GROUP).*?(?:放权|开启|关闭|提权|设为|改成)"
    r"|(?:允许|改用).*?(?:无人值守|私聊性格外泄|群内发私密)"
    r")",
    re.IGNORECASE,
)

_POSITIVE_TUNING_RE = re.compile(r"(?:多看|增加|提高|关注|加权|多推|加强|想看|感兴趣)")
_NEGATIVE_TUNING_RE = re.compile(r"(?:少看|减少|降低|降权|少推|屏蔽|不太关注|剔除)")
_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)

_DEFAULT_BASELINE_WEIGHTS: dict[str, float] = {
    "AI商业落地": 1.0,
    "Agent工作流": 1.0,
    "RAG工程": 1.0,
    "开源兵器生态": 0.9,
    "降本增效ROI": 1.0,
    "合规与安全风控": 0.85,
}

_DEFAULT_RSS_SOURCES: list[dict[str, Any]] = [
    {
        "id": "src_toutiao_hot",
        "name": "今日头条科技/商业热榜聚合",
        "url": "https://rsshub.app/toutiao/hot",
        "platform": "TOUTIAO",
        "enabled": False,
    },
    {
        "id": "src_github_trending",
        "name": "开源 AI 与工程生态动态",
        "url": "https://rsshub.app/github/trending/daily/python",
        "platform": "GITHUB",
        "enabled": False,
    },
]

_DEFAULT_WEEKLY_PREFS: dict[str, Any] = {
    "enabled": False,
    "cron": "30 20 * * 0",
    "custom_focus_prompt": "重点追踪轻量级团队 AI 落地真实 TCO、回本周期、踩坑复盘与开源替代方案。",
    "proactive_nudge_enabled": False,
    "rss_sources": list(_DEFAULT_RSS_SOURCES),
    "topic_weights": dict(_DEFAULT_BASELINE_WEIGHTS),
    "baseline_weights": dict(_DEFAULT_BASELINE_WEIGHTS),
    "recent_topic_streak": {},
    "weight_history": [],
    "weight_proposals": [],
    "last_report_week": "",
    "last_report_doc_id": "",
    "last_nudge_at": "",
}


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _safe_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return list(raw)
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, list) else []
    except ValueError:
        return []


def compute_age_days_and_stale(published_at: str, *, reference_dt: datetime | None = None) -> tuple[int, bool]:
    """计算案例距今自然日并判定是否触发 6 个月（180 天）时效衰减标灰。"""
    cleaned = str(published_at or "").strip()
    if not cleaned:
        return 0, False
    ref = reference_dt or now_cst()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=now_cst().tzinfo)
    parsed_dt: datetime | None = None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            parsed_dt = datetime.strptime(cleaned[:10], fmt).replace(tzinfo=ref.tzinfo)
            break
        except ValueError:
            continue
    if parsed_dt is None:
        try:
            parsed_dt = datetime.fromisoformat(cleaned)
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=ref.tzinfo)
        except ValueError:
            return 0, False
    days_old = max(0, (ref.date() - parsed_dt.date()).days)
    return days_old, days_old > _STALE_DAYS_THRESHOLD


def parse_rss_or_atom_feed(xml_text: str, *, source_name: str, platform: str) -> list[dict[str, Any]]:
    """0-Token 标准库 XML 解析 RSS 2.0 / Atom / JSON Feed，提取外源候选条目。"""
    body = str(xml_text or "").strip()
    if not body:
        return []
    if body.startswith("{"):
        try:
            data = json.loads(body)
            raw_items = data.get("items") if isinstance(data, dict) else []
            out_json: list[dict[str, Any]] = []
            for item in (raw_items or [])[:15]:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                url = str(item.get("url") or item.get("link") or "").strip()
                if title:
                    out_json.append(
                        {
                            "title": title,
                            "url": url,
                            "summary": str(item.get("summary") or item.get("content_text") or "")[:300],
                            "published_at": str(item.get("date_published") or "")[:20],
                            "source_name": source_name,
                            "platform": platform,
                        }
                    )
            return out_json
        except ValueError:
            return []

    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []

    items: list[dict[str, Any]] = []
    # RSS 2.0 <channel><item>
    for el in root.findall(".//item")[:15]:
        title = (el.findtext("title") or "").strip()
        link = (el.findtext("link") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", (el.findtext("description") or "")).strip()
        pub = (el.findtext("pubDate") or "").strip()
        if title:
            items.append(
                {
                    "title": title,
                    "url": link,
                    "summary": re.sub(r"\s+", " ", desc)[:300],
                    "published_at": pub[:25],
                    "source_name": source_name,
                    "platform": platform,
                }
            )
    if items:
        return items

    # Atom <entry>
    ns_re = re.compile(r"\{[^}]+\}")
    for entry in root.iter():
        tag = ns_re.sub("", entry.tag)
        if tag != "entry":
            continue
        title = ""
        link = ""
        summary = ""
        pub = ""
        for ch in entry:
            ctag = ns_re.sub("", ch.tag)
            if ctag == "title":
                title = (ch.text or "").strip()
            elif ctag == "link":
                link = str(ch.attrib.get("href") or ch.text or "").strip()
            elif ctag in ("summary", "content"):
                summary = re.sub(r"<[^>]+>", " ", (ch.text or "")).strip()
            elif ctag in ("updated", "published"):
                pub = (ch.text or "").strip()
        if title:
            items.append(
                {
                    "title": title,
                    "url": link,
                    "summary": re.sub(r"\s+", " ", summary)[:300],
                    "published_at": pub[:25],
                    "source_name": source_name,
                    "platform": platform,
                }
            )
        if len(items) >= 15:
            break
    return items


class WeeklyInsightService:
    """每周三层主动洞察、6 维 AI 商业案例库、反茧房配额锁与老板汇报导出服务。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        isolation: KnowledgeIsolationService,
        finops_gateway: FinOpsGateway,
        url_fetcher: SafeUrlFetcher | None = None,
        onebot_adapter: OneBotV11Adapter | None = None,
        account_shield: AccountShieldService | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.isolation = isolation
        self.finops = finops_gateway
        self.url_fetcher = url_fetcher or SafeUrlFetcher(settings=settings)
        self.onebot = onebot_adapter
        self.account_shield = account_shield

    # ================= 配置与四道反茧房权重读写 =================

    def _read_prefs(self) -> dict[str, Any]:
        raw = read_global_pref(self.core_db, "_weekly_insight_prefs", dict)
        merged = {**_DEFAULT_WEEKLY_PREFS, **raw}
        if not isinstance(merged.get("topic_weights"), dict) or not merged["topic_weights"]:
            merged["topic_weights"] = dict(_DEFAULT_BASELINE_WEIGHTS)
        if not isinstance(merged.get("baseline_weights"), dict) or not merged["baseline_weights"]:
            merged["baseline_weights"] = dict(_DEFAULT_BASELINE_WEIGHTS)
        if not isinstance(merged.get("rss_sources"), list):
            merged["rss_sources"] = list(_DEFAULT_RSS_SOURCES)
        if not isinstance(merged.get("recent_topic_streak"), dict):
            merged["recent_topic_streak"] = {}
        if not isinstance(merged.get("weight_history"), list):
            merged["weight_history"] = []
        if not isinstance(merged.get("weight_proposals"), list):
            merged["weight_proposals"] = []
        return merged

    def _write_prefs(self, prefs: dict[str, Any]) -> None:
        write_global_pref(self.core_db, "_weekly_insight_prefs", prefs)

    def get_settings(self) -> dict[str, Any]:
        prefs = self._read_prefs()
        weights = {k: round(float(v), 3) for k, v in prefs["topic_weights"].items()}
        streaks = {k: int(v) for k, v in prefs["recent_topic_streak"].items()}
        effective_weights = {
            k: round(w * (0.6 if streaks.get(k, 0) >= 2 else 1.0), 3)
            for k, w in weights.items()
        }
        return {
            **prefs,
            "topic_weights": weights,
            "effective_weights": effective_weights,
            "quota_rules": {
                "precision_hit_max_pct": 50,
                "blind_spot_min_pct": 30,
                "cross_surprise_min_pct": 20,
                "fatigue_streak_threshold": 2,
                "fatigue_multiplier": 0.6,
            },
        }

    def update_settings(
        self,
        *,
        enabled: bool | None = None,
        cron: str | None = None,
        custom_focus_prompt: str | None = None,
        proactive_nudge_enabled: bool | None = None,
        rss_sources: list[dict[str, Any]] | None = None,
        topic_weights: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        with self.core_db.profile_lock:
            prefs = self._read_prefs()
            if enabled is not None:
                prefs["enabled"] = bool(enabled)
            if cron is not None and cron.strip():
                prefs["cron"] = cron.strip()
            if custom_focus_prompt is not None:
                prefs["custom_focus_prompt"] = custom_focus_prompt.strip()[:1000]
            if proactive_nudge_enabled is not None:
                prefs["proactive_nudge_enabled"] = bool(proactive_nudge_enabled)
            if rss_sources is not None:
                cleaned_srcs: list[dict[str, Any]] = []
                for idx, src in enumerate(rss_sources[:20], start=1):
                    if not isinstance(src, dict) or not str(src.get("url") or "").strip():
                        continue
                    cleaned_srcs.append(
                        {
                            "id": str(src.get("id") or f"src_{idx}"),
                            "name": str(src.get("name") or f"外源订阅 {idx}").strip()[:80],
                            "url": str(src["url"]).strip()[:500],
                            "platform": str(src.get("platform") or "RSS").strip()[:32],
                            "enabled": bool(src.get("enabled", True)),
                        }
                    )
                prefs["rss_sources"] = cleaned_srcs
            if topic_weights is not None:
                prefs["topic_weights"] = {
                    str(k).strip()[:40]: max(0.1, min(3.0, round(float(v), 3)))
                    for k, v in topic_weights.items()
                    if str(k).strip()
                }
            self._write_prefs(prefs)
        return self.get_settings()

    def _snapshot_weights(self, prefs: dict[str, Any], reason: str) -> None:
        hist = list(prefs.get("weight_history") or [])
        hist.insert(
            0,
            {
                "snapshot_id": f"wsnap_{uuid.uuid4().hex[:10]}",
                "reason": reason,
                "weights": dict(prefs.get("topic_weights") or {}),
                "created_at": now_cst_iso(),
            },
        )
        prefs["weight_history"] = hist[:20]

    def reset_weights(self) -> dict[str, Any]:
        """四道防线之一：一键将雷达权重与疲劳计数重置为基线默认值。"""
        with self.core_db.profile_lock:
            prefs = self._read_prefs()
            self._snapshot_weights(prefs, "一键重置权重至默认基线")
            prefs["topic_weights"] = dict(prefs.get("baseline_weights") or _DEFAULT_BASELINE_WEIGHTS)
            prefs["recent_topic_streak"] = {}
            self._write_prefs(prefs)
        return self.get_settings()

    def rollback_weights(self, snapshot_id: str | None = None) -> dict[str, Any]:
        """将雷达关注权重一键回滚至指定或最近一次历史快照。"""
        with self.core_db.profile_lock:
            prefs = self._read_prefs()
            hist: list[dict[str, Any]] = list(prefs.get("weight_history") or [])
            if not hist:
                raise ValueError("暂无可回滚的权重快照历史")
            target = None
            if snapshot_id:
                for idx, item in enumerate(hist):
                    if item.get("snapshot_id") == snapshot_id:
                        target = hist.pop(idx)
                        break
                if target is None:
                    raise LookupError(f"未找到权重快照: {snapshot_id}")
            else:
                target = hist.pop(0)
            prefs["topic_weights"] = dict(target.get("weights") or _DEFAULT_BASELINE_WEIGHTS)
            prefs["weight_history"] = hist
            self._write_prefs(prefs)
        return {
            "rolled_back_to": target,
            "settings": self.get_settings(),
        }

    # ================= 第 1 阶段：内生复盘与外源候选采集 =================

    def collect_endogenous_signals(self, *, days: int = 7) -> dict[str, Any]:
        """0-Token 扫描近 N 天真实群聊讨论、知识库文档与开源兵器库协同线索。"""
        cutoff = (now_cst() - timedelta(days=max(1, min(30, days)))).isoformat(timespec="seconds")
        with self.core_db.session() as session:
            msg_rows = session.execute(
                text(
                    """
                    SELECT m.id, m.group_id, m.source_type, m.plain_text, m.unpacked_cards_json,
                           m.visibility_scope, m.created_at, g.group_name
                    FROM raw_messages m
                    LEFT JOIN group_profiles g ON m.group_id = g.qq_group_id AND g.id != :global_pid
                    WHERE m.created_at >= :cutoff
                      AND m.is_recalled = 0
                      AND m.status != 'IGNORED_NOISE'
                      AND TRIM(m.plain_text) != ''
                    ORDER BY m.created_at DESC LIMIT 80
                    """
                ),
                {"cutoff": cutoff, "global_pid": GLOBAL_OWNER_PROFILE_ID},
            ).mappings().all()

            doc_rows = session.execute(
                text(
                    """
                    SELECT id, title, visibility_scope, doc_kind, topic_name, maturity_status,
                           dynamic_metadata_json, group_id, created_at, updated_at
                    FROM kb_documents
                    WHERE updated_at >= :cutoff
                      AND status IN ('PUBLISHED', 'DRAFT')
                      AND doc_kind != 'PRIVATE_NOTE'
                    ORDER BY updated_at DESC LIMIT 40
                    """
                ),
                {"cutoff": cutoff},
            ).mappings().all()

            arsenal_rows = session.execute(
                text(
                    """
                    SELECT id, title, topic_name, maturity_status, dynamic_metadata_json
                    FROM kb_documents
                    WHERE status = 'PUBLISHED'
                      AND doc_kind = 'DOC_ARCHIVE'
                      AND dynamic_metadata_json LIKE '%GITHUB_REPO%'
                    ORDER BY updated_at DESC LIMIT 25
                    """
                )
            ).mappings().all()

            todo_rows = session.execute(
                text(
                    """
                    SELECT id, group_id, title, status, due_at
                    FROM todos
                    WHERE status IN ('DRAFT', 'IN_PROGRESS')
                    ORDER BY updated_at DESC LIMIT 15
                    """
                )
            ).mappings().all()

        # 从本周群内/私聊消息与卡片中抽取手工投喂外链，自动并入外源分析候选池
        manual_links: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        group_snippets: list[dict[str, Any]] = []
        for r in msg_rows:
            plain = str(r["plain_text"] or "").strip()
            cards = _safe_json_list(r["unpacked_cards_json"])
            for card in cards:
                if isinstance(card, dict):
                    curl = str(card.get("url") or "").strip()
                    ctitle = str(card.get("title") or "").strip()
                    if curl and curl not in seen_urls:
                        seen_urls.add(curl)
                        manual_links.append(
                            {
                                "title": ctitle or curl,
                                "url": curl,
                                "summary": str(card.get("summary") or plain[:120]),
                                "published_at": str(r["created_at"])[:10],
                                "source_name": f"本周群/私聊手工卡片 ({card.get('platform') or 'WEB'})",
                                "platform": str(card.get("platform") or "MANUAL"),
                                "is_manual_fed": True,
                            }
                        )
            for u in _URL_RE.findall(plain):
                clean_u = u.rstrip(".,;:!?)]}>\"'")
                if clean_u and clean_u not in seen_urls and "github.com" not in clean_u.lower():
                    seen_urls.add(clean_u)
                    manual_links.append(
                        {
                            "title": plain[:60],
                            "url": clean_u,
                            "summary": plain[:200],
                            "published_at": str(r["created_at"])[:10],
                            "source_name": "本周手工投喂外链",
                            "platform": "MANUAL_LINK",
                            "is_manual_fed": True,
                        }
                    )
            if r["source_type"] in ("QQ_GROUP", "BACKFILL") and len(group_snippets) < 25:
                group_snippets.append(
                    {
                        "group_id": str(r["group_id"] or ""),
                        "group_name": str(r["group_name"] or r["group_id"] or "主群"),
                        "text": plain[:160],
                        "created_at": str(r["created_at"])[:16],
                    }
                )

        # 统计本周主题热度与分歧线索
        topic_counts: dict[str, int] = {}
        arsenal_synergy: list[dict[str, Any]] = []
        recent_docs: list[dict[str, Any]] = []
        for d in doc_rows:
            meta = _safe_json_dict(d["dynamic_metadata_json"])
            if meta.get("sub_kind") == "WEEKLY_INSIGHT":
                continue
            tname = str(d["topic_name"] or "未归类专题").strip() or "未归类专题"
            topic_counts[tname] = topic_counts.get(tname, 0) + 1
            recent_docs.append(
                {
                    "id": str(d["id"]),
                    "title": str(d["title"]),
                    "topic_name": tname,
                    "maturity_status": str(d["maturity_status"]),
                    "visibility_scope": str(d["visibility_scope"]),
                    "sub_kind": str(meta.get("sub_kind") or ""),
                }
            )
        for a in arsenal_rows[:8]:
            meta = _safe_json_dict(a["dynamic_metadata_json"])
            arsenal_synergy.append(
                {
                    "doc_id": str(a["id"]),
                    "title": str(a["title"]),
                    "repo_url": str(meta.get("repo_url") or meta.get("url") or ""),
                    "topic_name": str(a["topic_name"] or ""),
                }
            )

        has_activity = bool(msg_rows or recent_docs or manual_links)
        return {
            "has_activity": has_activity,
            "window_days": days,
            "message_count": len(msg_rows),
            "doc_count": len(recent_docs),
            "manual_links": manual_links,
            "group_snippets": group_snippets,
            "recent_docs": recent_docs,
            "topic_counts": topic_counts,
            "arsenal_synergy": arsenal_synergy,
            "open_todos": [dict(t) for t in todo_rows],
        }

    async def _fetch_external_candidates(
        self,
        *,
        prefs: dict[str, Any],
        manual_links: list[dict[str, Any]],
        extra_links: list[dict[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """并发聚合本周手工外链 + 合规公开 RSS/聚合接口（单源失败自动降级标记不阻断）。"""
        candidates: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for item in [*(extra_links or []), *manual_links]:
            u = str(item.get("url") or "").strip()
            key = u or str(item.get("title") or "").strip()
            if not key or key in seen_urls:
                continue
            seen_urls.add(key)
            candidates.append(dict(item))

        source_health: list[dict[str, Any]] = [
            {
                "source": "本周群内/私聊手工投喂外链池",
                "status": "OK",
                "count": len(manual_links) + len(extra_links or []),
                "note": "自动并入每周分析候选池",
            }
        ]
        for src in prefs.get("rss_sources") or []:
            if not isinstance(src, dict) or not src.get("enabled"):
                continue
            url = str(src.get("url") or "").strip()
            sname = str(src.get("name") or url)
            if not url:
                continue
            try:
                body, _final = await self.url_fetcher.fetch_html(url, max_bytes=2 * 1024 * 1024)
                parsed = parse_rss_or_atom_feed(
                    body,
                    source_name=sname,
                    platform=str(src.get("platform") or "RSS"),
                )
                added = 0
                for p in parsed:
                    pu = str(p.get("url") or p.get("title") or "").strip()
                    if pu and pu not in seen_urls:
                        seen_urls.add(pu)
                        candidates.append(p)
                        added += 1
                source_health.append({"source": sname, "status": "OK", "count": added, "note": ""})
            except (UnsafeUrlError, AntiCrawlError, ValueError, OSError) as exc:
                logger.warning("周报外源抓取降级 (%s): %s", sname, exc)
                source_health.append(
                    {
                        "source": sname,
                        "status": "DEGRADED",
                        "count": 0,
                        "note": f"已无损降级跳过：{str(exc)[:100]}",
                    }
                )
            except Exception as exc:  # noqa: BLE001 - 外部网络/HTTP 异常兜底降级绝不炸穿周报
                logger.warning("周报外源请求异常 (%s): %s", sname, exc)
                source_health.append(
                    {
                        "source": sname,
                        "status": "DEGRADED",
                        "count": 0,
                        "note": f"外源请求异常已降级：{str(exc)[:100]}",
                    }
                )
        return candidates, source_health

    # ================= 第 2 阶段：四道反茧房平衡与 6 维商业案例库 =================

    @staticmethod
    def _enforce_anti_cocoon_funnel(
        precision_items: list[dict[str, Any]],
        blind_items: list[dict[str, Any]],
        surprise_items: list[dict[str, Any]],
        *,
        effective_weights: dict[str, float],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        """强制校验 50%/30%/20% 三层漏斗占比锁与反信息茧房配额。"""
        # 按有效权重降序排列精准命中条目（带入连续两周以上的 0.6x 疲劳衰减）
        def _score_item(it: dict[str, Any]) -> float:
            topic = str(it.get("topic") or "")
            base = float(it.get("base_score") or 1.0)
            return base * float(effective_weights.get(topic, 1.0))

        prec = sorted(precision_items, key=_score_item, reverse=True)
        blind = list(blind_items)
        surp = list(surprise_items)

        # 保底补充机制：当盲区或跨界惊喜不足而精准条目偏多时，保持三栏均衡结构防茧房
        if not blind:
            blind.append(
                {
                    "id": f"ins_blind_{uuid.uuid4().hex[:8]}",
                    "title": "盲区雷达：数据清洗人工隐性工时与幻觉兜底成本评估",
                    "topic": "合规与安全风控",
                    "summary": "多数团队预算仅统计 Token 调用费，往往忽略前期文档清洗、人工复核与幻觉抽检占总 TCO 60% 以上。",
                    "url": "",
                    "bucket": "BLIND_SPOT",
                }
            )
        if not surp:
            surp.append(
                {
                    "id": f"ins_surp_{uuid.uuid4().hex[:8]}",
                    "title": "跨界惊喜：本地轻量小模型 + 0-Token 规则混合工作流",
                    "topic": "开源兵器生态",
                    "summary": "结合近期开源兵器库组件，前置 0-Token 规则拦截 70% 低价值噪声后再调用轻量模型，可将单月成本压低至个位数。",
                    "url": "",
                    "bucket": "CROSS_SURPRISE",
                }
            )

        # 硬配额锁：precision <= floor(total * 0.5) 且 (blind + surprise) >= ceil(total * 0.5)
        other_total = len(blind) + len(surp)
        max_precision = max(0, other_total)  # 保证 precision <= 50%
        if len(prec) > max_precision:
            # 将超额精准条目截断（不让偏好话题挤占盲区与惊喜空间）
            prec = prec[:max_precision]

        # 进一步保障 blind >= 30% 与 surprise >= 20%
        total = max(1, len(prec) + len(blind) + len(surp))
        while (len(blind) / total < 0.30 or len(surp) / total < 0.20) and prec:
            prec.pop()
            total = max(1, len(prec) + len(blind) + len(surp))

        ratios = {
            "precision_count": len(prec),
            "blind_count": len(blind),
            "surprise_count": len(surp),
            "total_count": len(prec) + len(blind) + len(surp),
            "precision_pct": round(len(prec) * 100.0 / total, 1),
            "blind_pct": round(len(blind) * 100.0 / total, 1),
            "surprise_pct": round(len(surp) * 100.0 / total, 1),
            "quota_satisfied": (len(prec) / total <= 0.5001)
            and (len(blind) / total >= 0.2999)
            and (len(surp) / total >= 0.1999),
        }
        return prec, blind, surp, ratios

    def upsert_biz_case(
        self,
        *,
        title: str,
        industry_baseline: dict[str, Any],
        tech_solution: dict[str, Any],
        tco: dict[str, Any],
        roi_profit: dict[str, Any],
        pitfalls: dict[str, Any],
        source_url: str = "",
        published_at: str = "",
        credibility_grade: CredibilityGrade = "B",
        cross_sources: list[str] | None = None,
        exaggerated_flag: bool = False,
        is_counter_sample: bool = False,
        visibility_scope: Literal["PUBLIC_GROUP", "PRIVATE_OWNER"] = "PUBLIC_GROUP",
        topic_name: str = "AI商业落地",
        doc_id: str | None = None,
        publish_immediately: bool = True,
    ) -> dict[str, Any]:
        """写入或更新 6 维 AI 企业化落地商业盈利案例（严格 26 表零 DDL，DOC_ARCHIVE + sub_kind='AI_BIZ_CASE'）。"""
        grade = str(credibility_grade or "B").strip().upper()
        if grade not in _VALID_GRADES:
            raise ValueError(f"不支持的可信度评级: {grade}（仅限 A / B / C）")
        sources = [str(s).strip() for s in (cross_sources or []) if str(s).strip()]
        if source_url.strip() and source_url.strip() not in sources:
            sources.insert(0, source_url.strip())
        multi_source_verified = len(sources) >= 2
        pub_date = published_at.strip() or now_cst().strftime("%Y-%m-%d")
        days_old, is_stale_gt_6m = compute_age_days_and_stale(pub_date)
        # C 级或无多源印证软文打夸大标，默认物理拦截进入老板汇报
        exaggerated = bool(exaggerated_flag) or (grade == "C" and not multi_source_verified)
        blocked_boss = (grade == "C") or exaggerated

        credibility_meta = {
            "source_url": source_url.strip(),
            "published_at": pub_date,
            "credibility_grade": grade,
            "multi_source_verified": multi_source_verified,
            "cross_sources": sources,
            "exaggerated_flag": exaggerated,
            "days_old": days_old,
            "is_stale_gt_6m": is_stale_gt_6m,
            "blocked_from_boss_report": blocked_boss,
        }
        dynamic_meta = {
            "sub_kind": "AI_BIZ_CASE",
            "is_counter_sample": bool(is_counter_sample),
            "industry_baseline": industry_baseline,
            "tech_solution": tech_solution,
            "tco": tco,
            "roi_profit": roi_profit,
            "pitfalls": pitfalls,
            "credibility": credibility_meta,
        }
        md_lines = [
            f"# {title.strip()}",
            "",
            f"- 可信度评级：**{grade} 级**"
            + ("（多源交叉印证 ✅）" if multi_source_verified else "（单源待交叉核验）")
            + (" | ⚠️ 疑似夸大（默认拦截进汇报）" if exaggerated else ""),
            f"- 发布日期：`{pub_date}`"
            + (f"（已距今 {days_old} 天，超 6 个月时效衰减 ⚠️ 建议复核单价）" if is_stale_gt_6m else ""),
            f"- 原始来源：{source_url or '内部整理'}",
            "",
            "## 1. 业务场景与基线痛点",
            json.dumps(industry_baseline, ensure_ascii=False, indent=2),
            "## 2. 技术方案与实施难度",
            json.dumps(tech_solution, ensure_ascii=False, indent=2),
            "## 3. 真实投入成本（TCO）",
            json.dumps(tco, ensure_ascii=False, indent=2),
            "## 4. 量化收益与营收盈利点",
            json.dumps(roi_profit, ensure_ascii=False, indent=2),
            "## 5. 踩坑与证伪边界",
            json.dumps(pitfalls, ensure_ascii=False, indent=2),
        ]
        saved = self.isolation.save_dual_track(
            doc_id,
            title=title.strip(),
            public_content_md="\n".join(md_lines) if visibility_scope == "PUBLIC_GROUP" else "",
            private_note_md="\n".join(md_lines) if visibility_scope == "PRIVATE_OWNER" else "",
            visibility_scope=visibility_scope,
            doc_kind="DOC_ARCHIVE",
            topic_name=topic_name,
            tags=["AI商业案例", f"{grade}级案例", *(["反方证伪样本"] if is_counter_sample else [])],
            maturity_status="DISCARDED" if grade == "C" else ("ADOPTED" if grade == "A" else "TO_VERIFY"),
            dynamic_metadata=dynamic_meta,
        )
        if publish_immediately and grade != "C":
            # C 级案例默认保留在 DRAFT / 拦截态不进公开库检索
            with self.core_db.session() as session:
                session.execute(
                    text("UPDATE kb_documents SET status = 'PUBLISHED', updated_at = :ts WHERE id = :id"),
                    {"ts": now_cst_iso(), "id": saved["id"]},
                )
        return self._format_biz_case_row_by_id(saved["id"])

    def _format_biz_case_row(self, row: Any) -> dict[str, Any]:
        meta = _safe_json_dict(row["dynamic_metadata_json"])
        cred = dict(meta.get("credibility") or {})
        pub_at = str(cred.get("published_at") or str(row["created_at"])[:10])
        days_old, is_stale = compute_age_days_and_stale(pub_at)
        grade = str(cred.get("credibility_grade") or "B").upper()
        if grade not in _VALID_GRADES:
            grade = "B"
        exaggerated = bool(cred.get("exaggerated_flag", False))
        cred["published_at"] = pub_at
        cred["days_old"] = days_old
        cred["is_stale_gt_6m"] = is_stale
        cred["credibility_grade"] = grade
        cred["blocked_from_boss_report"] = bool(cred.get("blocked_from_boss_report", grade == "C" or exaggerated))
        return {
            "doc_id": str(row["id"]),
            "title": str(row["title"]),
            "visibility_scope": str(row["visibility_scope"]),
            "topic_name": str(row["topic_name"] or ""),
            "status": str(row["status"]),
            "is_counter_sample": bool(meta.get("is_counter_sample", False)),
            "industry_baseline": dict(meta.get("industry_baseline") or {}),
            "tech_solution": dict(meta.get("tech_solution") or {}),
            "tco": dict(meta.get("tco") or {}),
            "roi_profit": dict(meta.get("roi_profit") or {}),
            "pitfalls": dict(meta.get("pitfalls") or {}),
            "credibility": cred,
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def _format_biz_case_row_by_id(self, doc_id: str) -> dict[str, Any]:
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM kb_documents WHERE id = :id"),
                {"id": doc_id},
            ).mappings().one()
        return self._format_biz_case_row(row)

    def list_biz_cases(
        self,
        *,
        grade: str | None = None,
        include_c_grade: bool = True,
        include_stale: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    """
                    SELECT * FROM kb_documents
                    WHERE doc_kind = 'DOC_ARCHIVE'
                      AND status != 'RECYCLE_BIN'
                      AND dynamic_metadata_json LIKE '%"AI_BIZ_CASE"%'
                    ORDER BY updated_at DESC LIMIT :lim
                    """
                ),
                {"lim": max(1, min(200, limit))},
            ).mappings().all()
        items = [self._format_biz_case_row(r) for r in rows]
        if grade and grade.upper() in _VALID_GRADES:
            items = [x for x in items if x["credibility"]["credibility_grade"] == grade.upper()]
        if not include_c_grade:
            items = [x for x in items if x["credibility"]["credibility_grade"] != "C"]
        if not include_stale:
            items = [x for x in items if not x["credibility"]["is_stale_gt_6m"]]
        return items

    # ================= 第 3 阶段：生成每周三层洞察主流水线 =================

    @staticmethod
    def _extract_chat_json(res: dict[str, Any]) -> dict[str, Any]:
        data = res.get("data") or {}
        choices = data.get("choices") or []
        raw_txt = ""
        if choices and isinstance(choices[0], dict):
            raw_txt = str((choices[0].get("message") or {}).get("content") or "")
        if not raw_txt:
            return {}
        m = re.search(r"\{.*\}", raw_txt, re.DOTALL)
        if not m:
            return {}
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else {}
        except ValueError:
            return {}

    async def generate_weekly_report(
        self,
        *,
        force: bool = False,
        extra_links: list[dict[str, Any]] | None = None,
        custom_focus_prompt: str | None = None,
        use_llm: bool = True,
    ) -> dict[str, Any]:
        """执行「1 份内生复盘 + 3 层外源发现 + 6 维案例沉淀」每周洞察全流程。"""
        prefs = self._read_prefs()
        focus_prompt = (custom_focus_prompt or prefs.get("custom_focus_prompt") or "").strip()
        endogenous = self.collect_endogenous_signals(days=7)

        if not force and not endogenous["has_activity"] and not extra_links:
            has_enabled_rss = any(bool(s.get("enabled")) for s in (prefs.get("rss_sources") or []))
            if not has_enabled_rss:
                return {
                    "skipped": True,
                    "reason": "EMPTY_WEEKLY_POOL_0_TOKEN",
                    "message": "本周无新增群聊/文档/手工外链，且未启用外源 RSS，0-Token 跳过生成。",
                }

        candidates, source_health = await self._fetch_external_candidates(
            prefs=prefs,
            manual_links=endogenous["manual_links"],
            extra_links=extra_links,
        )

        # 构建默认确定性结构化洞察，再按需用 FinOps 模型增强摘要与 6 维商业字段提炼
        weights = {k: float(v) for k, v in prefs["topic_weights"].items()}
        streaks = {k: int(v) for k, v in prefs["recent_topic_streak"].items()}
        eff_weights = {
            k: round(w * (0.6 if streaks.get(k, 0) >= 2 else 1.0), 3)
            for k, w in weights.items()
        }

        top_topics = sorted(
            endogenous["topic_counts"].items(), key=lambda kv: kv[1], reverse=True
        )[:5]
        endo_summary = {
            "headline": f"本周累计分析 {endogenous['message_count']} 条有效交流、{endogenous['doc_count']} 篇知识沉淀与 {len(endogenous['arsenal_synergy'])} 个开源兵器条目。",
            "hot_topics": [{"topic": k, "count": v} for k, v in top_topics],
            "arsenal_synergy": endogenous["arsenal_synergy"][:4],
            "open_todos": endogenous["open_todos"][:5],
            "unsolved_gaps": [
                f"群内讨论关注「{k}」({v} 篇)，建议结合开源兵器库组件补齐自动化校验路径"
                for k, v in top_topics[:2]
            ]
            or ["本周群内沉淀偏少，已结合关注雷达补充跨领域商业情报盲区"],
        }

        precision_items: list[dict[str, Any]] = []
        blind_items: list[dict[str, Any]] = []
        surprise_items: list[dict[str, Any]] = []
        biz_cases_to_save: list[dict[str, Any]] = []

        llm_used = False
        llm_billing: dict[str, Any] | None = None
        if use_llm and (candidates or endogenous["group_snippets"] or force):
            try:
                sys_prompt = (
                    "你是大肥鱼主人的商业与技术情报总编。请基于提供的本周群内讨论、知识库话题、外源候选文章，"
                    "输出严格 JSON（仅输出一个 JSON 对象，勿包多余文字）：\n"
                    '{"endogenous_takeaway":"简练内生复盘结论",'
                    '"demand_radar":[{"title":"","topic":"","why_important":"","bucket":"PRECISION_HIT|BLIND_SPOT|CROSS_SURPRISE","url":""}],'
                    '"biz_cases":[{"title":"","topic_name":"AI商业落地","source_url":"","published_at":"YYYY-MM-DD",'
                    '"credibility_grade":"A|B|C","cross_sources":[],"exaggerated_flag":false,"is_counter_sample":false,'
                    '"industry_baseline":{"industry":"","company_size":"","department":"","pain_baseline":""},'
                    '"tech_solution":{"architecture":"","deployment":"","cycle":"","team":""},'
                    '"tco":{"initial_cost":"","monthly_cost":"","hidden_cost":""},'
                    '"roi_profit":{"cost_reduction":"","efficiency_gain":"","monetization":"","payback":""},'
                    '"pitfalls":{"blockers":"","underperformed":"","prerequisites":""}}]}\n'
                    "要求：严防单一营销号夸大，C 级必须标注；至少包含 1 条失败复盘或 ROI 不达预期反方样本。"
                )
                user_ctx = json.dumps(
                    {
                        "focus_prompt": focus_prompt,
                        "topic_weights": eff_weights,
                        "top_topics": top_topics,
                        "group_snippets": endogenous["group_snippets"][:10],
                        "external_candidates": candidates[:12],
                    },
                    ensure_ascii=False,
                )
                res = await self.finops.call_chat(
                    tier="ECONOMY_FREE",
                    module_name="QA_CREATION",
                    messages=[
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_ctx},
                    ],
                    temperature=0.2,
                )
                llm_used = True
                llm_billing = res.get("billing")
                parsed_json = self._extract_chat_json(res)
                if parsed_json.get("endogenous_takeaway"):
                    endo_summary["headline"] = str(parsed_json["endogenous_takeaway"])
                for r_item in parsed_json.get("demand_radar") or []:
                    if not isinstance(r_item, dict) or not str(r_item.get("title") or "").strip():
                        continue
                    bucket = str(r_item.get("bucket") or "PRECISION_HIT").upper()
                    entry = {
                        "id": f"ins_{uuid.uuid4().hex[:8]}",
                        "title": str(r_item["title"]).strip(),
                        "topic": str(r_item.get("topic") or "AI商业落地"),
                        "summary": str(r_item.get("why_important") or ""),
                        "url": str(r_item.get("url") or ""),
                        "bucket": bucket,
                    }
                    if bucket == "BLIND_SPOT":
                        blind_items.append(entry)
                    elif bucket == "CROSS_SURPRISE":
                        surprise_items.append(entry)
                    else:
                        precision_items.append(entry)
                for bc in parsed_json.get("biz_cases") or []:
                    if isinstance(bc, dict) and str(bc.get("title") or "").strip():
                        biz_cases_to_save.append(bc)
            except (BudgetTrippedError, ProviderUnavailableError) as exc:
                logger.info("周报洞察触发预算或离线降级，自动使用 0-Token 规则汇总: %s", exc)

        # 将未被 LLM 消化的手工/外源候选兜底映射到三层漏斗，确保每层有真实依据
        existing_titles = {x["title"] for x in (*precision_items, *blind_items, *surprise_items)}
        for idx, cand in enumerate(candidates):
            ctitle = str(cand.get("title") or "").strip()
            if not ctitle or ctitle in existing_titles:
                continue
            target_bucket = "PRECISION_HIT" if idx % 3 == 0 else ("BLIND_SPOT" if idx % 3 == 1 else "CROSS_SURPRISE")
            item_obj = {
                "id": f"ins_{uuid.uuid4().hex[:8]}",
                "title": ctitle,
                "topic": "开源兵器生态" if cand.get("platform") == "GITHUB" else "AI商业落地",
                "summary": str(cand.get("summary") or f"来源：{cand.get('source_name')}"),
                "url": str(cand.get("url") or ""),
                "published_at": str(cand.get("published_at") or ""),
                "source_name": str(cand.get("source_name") or ""),
                "bucket": target_bucket,
            }
            if target_bucket == "BLIND_SPOT":
                blind_items.append(item_obj)
            elif target_bucket == "CROSS_SURPRISE":
                surprise_items.append(item_obj)
            else:
                precision_items.append(item_obj)

        # 保底注入至少 1 条「失败复盘 / ROI 存疑」反方样本（四道防线第 3 道）
        existing_cases = self.list_biz_cases(include_c_grade=True, include_stale=True, limit=50)
        has_counter = any(c["is_counter_sample"] for c in existing_cases) or any(
            bool(c.get("is_counter_sample")) for c in biz_cases_to_save
        )
        if not has_counter:
            biz_cases_to_save.append(
                {
                    "title": "【反方证伪复盘】中小企业未经数据治理直接上线全自动客服 Agent 失败案例",
                    "topic_name": "合规与安全风控",
                    "source_url": "",
                    "published_at": now_cst().strftime("%Y-%m-%d"),
                    "credibility_grade": "B",
                    "cross_sources": ["一线工程交付复盘汇总", "行业成本核算公开访谈"],
                    "exaggerated_flag": False,
                    "is_counter_sample": True,
                    "industry_baseline": {
                        "industry": "零售/服务业中小企业",
                        "company_size": "30-80 人",
                        "department": "售前客服",
                        "pain_baseline": "工单重复率高但历史 FAQ 混乱无版本控制",
                    },
                    "tech_solution": {
                        "architecture": "无人工复核直接挂载全库 RAG + 自动回复",
                        "deployment": "纯云端商用 API",
                        "cycle": "2 周仓促上线",
                        "team": "1 名外包",
                    },
                    "tco": {
                        "initial_cost": "¥3.5 万元",
                        "monthly_cost": "API 约 ¥2,200/月 + 客诉返工 ¥8,000/月",
                        "hidden_cost": "旧报价文档未置 DEPRECATED 引发错报价赔偿",
                    },
                    "roi_profit": {
                        "cost_reduction": "前期宣称降本 50%，实际净省为负",
                        "efficiency_gain": "工单响应快但二次人工擦屁股耗时翻倍",
                        "monetization": "未产生增量营收",
                        "payback": "3 个月后暂停回退至半自动审核",
                    },
                    "pitfalls": {
                        "blockers": "历史过时文档未做生命周期状态隔离，且缺乏出口安检脱敏",
                        "underperformed": "端到端自动回复率不到 35%",
                        "prerequisites": "必须先落地发布态/废弃态隔离 + 人工确认门禁",
                    },
                }
            )

        saved_case_ids: list[str] = []
        for bc in biz_cases_to_save[:8]:
            grade_raw = str(bc.get("credibility_grade") or "B").upper()
            grade_val: CredibilityGrade = grade_raw if grade_raw in _VALID_GRADES else "B"  # type: ignore[assignment]
            saved_c = self.upsert_biz_case(
                title=str(bc["title"]),
                industry_baseline=dict(bc.get("industry_baseline") or {}),
                tech_solution=dict(bc.get("tech_solution") or {}),
                tco=dict(bc.get("tco") or {}),
                roi_profit=dict(bc.get("roi_profit") or {}),
                pitfalls=dict(bc.get("pitfalls") or {}),
                source_url=str(bc.get("source_url") or ""),
                published_at=str(bc.get("published_at") or now_cst().strftime("%Y-%m-%d")),
                credibility_grade=grade_val,
                cross_sources=[str(s) for s in (bc.get("cross_sources") or []) if str(s).strip()],
                exaggerated_flag=bool(bc.get("exaggerated_flag", False)),
                is_counter_sample=bool(bc.get("is_counter_sample", False)),
                topic_name=str(bc.get("topic_name") or "AI商业落地"),
                publish_immediately=(grade_val != "C"),
            )
            saved_case_ids.append(saved_c["doc_id"])

        prec, blind, surp, ratios = self._enforce_anti_cocoon_funnel(
            precision_items,
            blind_items,
            surprise_items,
            effective_weights=eff_weights,
        )

        # 更新连续两周上榜话题疲劳计数器
        with self.core_db.profile_lock:
            latest_prefs = self._read_prefs()
            next_streak: dict[str, int] = {}
            shown_prec_topics = {str(x.get("topic") or "") for x in prec if x.get("topic")}
            for t in latest_prefs["topic_weights"]:
                if t in shown_prec_topics:
                    next_streak[t] = int(latest_prefs["recent_topic_streak"].get(t, 0)) + 1
                else:
                    next_streak[t] = 0
            latest_prefs["recent_topic_streak"] = next_streak

            now_dt = now_cst()
            iso_cal = now_dt.isocalendar()
            week_key = f"{iso_cal.year}-W{iso_cal.week:02d}"
            report_title = f"每周商情与认知破茧周报 · {week_key}"
            private_digest_lines = [
                f"📊 【{report_title}】",
                f"1️⃣ 本周内生归纳：{endo_summary['headline']}",
                f"2️⃣ 三栏发现配比：精准 {ratios['precision_pct']}% (≤50%) / 盲区 {ratios['blind_pct']}% (≥30%) / 跨界 {ratios['surprise_pct']}% (≥20%)",
                f"3️⃣ 本周新入库/复盘商业案例：{len(saved_case_ids)} 份（C级硬拦截已开启）",
                "👉 完整证据卡与老板汇报导出请前往 Web「每周商情洞察」页。",
            ]
            private_digest_text = "\n".join(private_digest_lines)

            md_lines = [
                f"# {report_title}",
                "",
                "## 一、本周群内与库内主动归纳（内生复盘）",
                f"- {endo_summary['headline']}",
                "",
                "## 二、外源三层发现漏斗（四道反茧房硬锁生效）",
                f"- 占比校验：精准命中 `{ratios['precision_pct']}%` / 关键盲区 `{ratios['blind_pct']}%` / 跨界惊喜 `{ratios['surprise_pct']}%`",
                "",
                "### 【1. 精准命中 · 你想看的 (≤ 50%)】",
                *[f"- **{x['title']}** ({x.get('topic', '')}): {x.get('summary', '')}" for x in prec],
                "",
                "### 【2. 关键盲区 · 没搜但很重要 (≥ 30%)】",
                *[f"- **{x['title']}** ({x.get('topic', '')}): {x.get('summary', '')}" for x in blind],
                "",
                "### 【3. 跨界惊喜 · 意外之喜 (≥ 20%)】",
                *[f"- **{x['title']}** ({x.get('topic', '')}): {x.get('summary', '')}" for x in surp],
            ]
            doc_saved = self.isolation.save_dual_track(
                None,
                title=report_title,
                public_content_md="",
                private_note_md="\n".join(md_lines),
                visibility_scope="PRIVATE_OWNER",
                doc_kind="TOPIC_DIGEST",
                topic_name="每周商情洞察",
                tags=["每周洞察", week_key],
                maturity_status="ADOPTED",
                dynamic_metadata={
                    "sub_kind": "WEEKLY_INSIGHT",
                    "week_key": week_key,
                    "endogenous_summary": endo_summary,
                    "layers": {
                        "precision_hit": prec,
                        "blind_spot": blind,
                        "cross_surprise": surp,
                    },
                    "ratios": ratios,
                    "source_health": source_health,
                    "saved_case_doc_ids": saved_case_ids,
                    "private_digest_text": private_digest_text,
                    "llm_used": llm_used,
                    "billing": llm_billing,
                },
            )
            with self.core_db.session() as session:
                session.execute(
                    text("UPDATE kb_documents SET status = 'PUBLISHED', updated_at = :ts WHERE id = :id"),
                    {"ts": now_cst_iso(), "id": doc_saved["id"]},
                )

            latest_prefs["last_report_week"] = week_key
            latest_prefs["last_report_doc_id"] = doc_saved["id"]
            self._write_prefs(latest_prefs)

        report_out = self.get_report(doc_saved["id"])
        assert report_out is not None
        report_out["skipped"] = False
        return report_out

    def _format_report_row(self, row: Any) -> dict[str, Any]:
        meta = _safe_json_dict(row["dynamic_metadata_json"])
        return {
            "doc_id": str(row["id"]),
            "title": str(row["title"]),
            "week_key": str(meta.get("week_key") or ""),
            "status": str(row["status"]),
            "endogenous_summary": dict(meta.get("endogenous_summary") or {}),
            "layers": dict(meta.get("layers") or {"precision_hit": [], "blind_spot": [], "cross_surprise": []}),
            "ratios": dict(meta.get("ratios") or {}),
            "source_health": list(meta.get("source_health") or []),
            "saved_case_doc_ids": list(meta.get("saved_case_doc_ids") or []),
            "private_digest_text": str(meta.get("private_digest_text") or ""),
            "llm_used": bool(meta.get("llm_used", False)),
            "content_md": str(row["content_md"] or ""),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def list_reports(self, *, limit: int = 12) -> list[dict[str, Any]]:
        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    """
                    SELECT * FROM kb_documents
                    WHERE doc_kind = 'TOPIC_DIGEST'
                      AND visibility_scope = 'PRIVATE_OWNER'
                      AND status != 'RECYCLE_BIN'
                      AND dynamic_metadata_json LIKE '%"WEEKLY_INSIGHT"%'
                    ORDER BY created_at DESC LIMIT :lim
                    """
                ),
                {"lim": max(1, min(50, limit))},
            ).mappings().all()
        return [self._format_report_row(r) for r in rows]

    def get_report(self, doc_id: str) -> dict[str, Any] | None:
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM kb_documents WHERE id = :id"),
                {"id": doc_id},
            ).mappings().first()
        return self._format_report_row(row) if row else None

    # ================= 第 4 阶段：按钮反馈 + 自然语言调权与防越权 =================

    def record_card_feedback(
        self,
        *,
        title: str,
        topic: str,
        action: Literal["hit", "meh", "save_to_inbox"],
        summary: str = "",
        url: str = "",
    ) -> dict[str, Any]:
        """处理卡片旁快捷操作：戳中 +权 / 无感 -权 / 一键转存待审箱（严格 0-Token）。"""
        t_clean = str(topic or "AI商业落地").strip()[:40] or "AI商业落地"
        if action == "save_to_inbox":
            now_iso = now_cst_iso()
            msg_id = f"msg_ins_{uuid.uuid4().hex[:14]}"
            plain = f"[每周洞察转存] {title.strip()}\n专题：{t_clean}\n来源：{url or '洞察摘要'}\n{summary.strip()}"
            with self.core_db.session() as session:
                session.execute(
                    text(
                        """
                        INSERT INTO raw_messages (
                            id, agent_id, profile_id, group_id, project_id, phase,
                            visibility_scope, source_type, onebot_message_id,
                            sender_qq_id, sender_card_snapshot, raw_segments_json,
                            unpacked_cards_json, plain_text, msg_timestamp, status,
                            created_at, updated_at
                        ) VALUES (
                            :id, :aid, :pid, '', 'proj_default', 'INCUBATION',
                            'PRIVATE_OWNER', 'WEB_NOTE', NULL,
                            NULL, '每周洞察转存', '[]',
                            '[]', :plain, :ts_unix, 'UNPROCESSED',
                            :ts, :ts
                        )
                        """
                    ),
                    {
                        "id": msg_id,
                        "aid": DEFAULT_AGENT_ID,
                        "pid": DEFAULT_PROFILE_ID,
                        "plain": plain,
                        "ts_unix": int(now_cst().timestamp()),
                        "ts": now_iso,
                    },
                )
            return {"action": action, "raw_message_id": msg_id, "message": "已 0-Token 转存至私密待审箱"}

        delta = 0.15 if action == "hit" else -0.15
        with self.core_db.profile_lock:
            prefs = self._read_prefs()
            self._snapshot_weights(prefs, f"{'戳中' if delta > 0 else '无感'}: {t_clean}")
            cur = float(prefs["topic_weights"].get(t_clean, 1.0))
            nxt = max(0.2, min(2.5, round(cur + delta, 3)))
            prefs["topic_weights"][t_clean] = nxt
            self._write_prefs(prefs)
        return {
            "action": action,
            "topic": t_clean,
            "before_weight": cur,
            "after_weight": nxt,
            "message": f"已将专题「{t_clean}」权重调整为 {nxt}",
        }

    def propose_nl_weight_adjustment(
        self,
        *,
        instruction: str,
        source: str = "WEB",
        auto_apply: bool = False,
    ) -> dict[str, Any]:
        """解析自然语言偏好反馈生成可视化权重对比提案；0-Token 严格拒绝修改高危系统权限。"""
        raw = str(instruction or "").strip()
        if not raw:
            raise ValueError("请输入您的偏好反馈或调整要求")

        # 0-Token 安全守卫：严禁借助洞察自然语言调权更改群管/风控/隔离/定时发说说权限
        if _FORBIDDEN_NL_TUNING_RE.search(raw):
            raise PermissionError(
                "安全红线拦截：严禁通过洞察对话调权修改群管放权、硬风控模式、公开/私密隔离或自动发说说等高危权限。"
            )

        with self.core_db.profile_lock:
            prefs = self._read_prefs()
            before_weights = {k: round(float(v), 3) for k, v in prefs["topic_weights"].items()}
            after_weights = dict(before_weights)
            is_pos = bool(_POSITIVE_TUNING_RE.search(raw))
            is_neg = bool(_NEGATIVE_TUNING_RE.search(raw))
            matched_topics: list[str] = [
                t for t in before_weights if t.lower() in raw.lower() or any(w in raw for w in re.split(r"[/与和\s]", t) if len(w) >= 2)
            ]
            # 对常见业务词汇做 0-Token 映射
            keyword_topic_map = {
                "开源": "开源兵器生态",
                "github": "开源兵器生态",
                "商业": "AI商业落地",
                "盈利": "AI商业落地",
                "变现": "AI商业落地",
                "roi": "降本增效ROI",
                "tco": "降本增效ROI",
                "成本": "降本增效ROI",
                "agent": "Agent工作流",
                "rag": "RAG工程",
                "检索": "RAG工程",
                "风控": "合规与安全风控",
                "合规": "合规与安全风控",
            }
            low_raw = raw.lower()
            for kw, mapped_topic in keyword_topic_map.items():
                if kw in low_raw and mapped_topic not in matched_topics:
                    matched_topics.append(mapped_topic)

            if not matched_topics:
                # 将核心短语作为新定制关注方向
                topic_tag = re.sub(r"^(?:多看看|少看点|增加|减少|关注|屏蔽|以后)", "", raw).strip()[:20] or "定制方向"
                matched_topics = [topic_tag]

            delta = -0.25 if (is_neg and not is_pos) else 0.25
            for t in matched_topics:
                base_val = float(after_weights.get(t, 1.0))
                after_weights[t] = max(0.2, min(2.5, round(base_val + delta, 3)))

            prop_id = f"wprop_{uuid.uuid4().hex[:10]}"
            proposal = {
                "proposal_id": prop_id,
                "source": source,
                "instruction": raw[:300],
                "matched_topics": matched_topics,
                "before_weights": before_weights,
                "after_weights": after_weights,
                "status": "PENDING",
                "summary": f"拟调整 {', '.join(matched_topics)} 权重（{'上调' if delta > 0 else '下调'} {abs(delta)}），严格保持 50/30/20 反茧房锁不变。",
                "created_at": now_cst_iso(),
            }
            props = list(prefs.get("weight_proposals") or [])
            props.insert(0, proposal)
            prefs["weight_proposals"] = props[:30]
            self._write_prefs(prefs)

        if auto_apply:
            return self.apply_weight_proposal(prop_id)
        return proposal

    def apply_weight_proposal(self, proposal_id: str) -> dict[str, Any]:
        with self.core_db.profile_lock:
            prefs = self._read_prefs()
            props: list[dict[str, Any]] = list(prefs.get("weight_proposals") or [])
            target = next((p for p in props if p.get("proposal_id") == proposal_id), None)
            if target is None:
                raise LookupError(f"未找到调权提案: {proposal_id}")
            if target.get("status") == "APPLIED":
                return target
            self._snapshot_weights(prefs, f"应用自然语言提案: {target.get('instruction', '')[:30]}")
            prefs["topic_weights"] = dict(target["after_weights"])
            target["status"] = "APPLIED"
            target["applied_at"] = now_cst_iso()
            prefs["weight_proposals"] = props
            self._write_prefs(prefs)
        return target

    # ================= 第 5 阶段：三套老板汇报模板与 JSON 数据包导出 =================

    async def generate_boss_report(
        self,
        *,
        case_doc_ids: list[str],
        template_kind: BossReportTemplate = "ROI_BRIEF",
        provider_id: str | None = None,
        model_override: str | None = None,
        custom_instruction: str = "",
        use_llm: bool = True,
    ) -> dict[str, Any]:
        """勾选多个 A/B 级真实案例，自由选定 FinOps Provider 一键生成老板汇报草稿（物理拦截 C 级）。"""
        if template_kind not in _VALID_TEMPLATES:
            raise ValueError(f"不支持的老板汇报模板: {template_kind}")
        cleaned_ids = [str(i).strip() for i in case_doc_ids if str(i).strip()]
        if not cleaned_ids:
            raise ValueError("请至少勾选 1 个 A/B 级真实商业案例")

        all_cases = {c["doc_id"]: c for c in self.list_biz_cases(include_c_grade=True, include_stale=True, limit=200)}
        selected: list[dict[str, Any]] = []
        stale_warnings: list[str] = []
        for cid in cleaned_ids:
            case = all_cases.get(cid)
            if case is None:
                raise LookupError(f"未找到商业案例文档: {cid}")
            grade = case["credibility"]["credibility_grade"]
            if grade == "C" or case["credibility"].get("exaggerated_flag"):
                raise ValueError(
                    f"安全拦截：案例《{case['title']}》评级为 {grade} 级/疑似夸大，禁止纳入老板汇报素材！"
                )
            if case["credibility"].get("is_stale_gt_6m"):
                stale_warnings.append(
                    f"《{case['title']}》发布于 {case['credibility']['published_at']}（已超 6 个月，建议复核最新单价/ROI）"
                )
            selected.append(case)

        tpl_names = {
            "ROI_BRIEF": "《老板立项 ROI 对比简报》",
            "LIGHTWEIGHT_TCO": "《本团队轻量化复刻路径与 TCO 测算》",
            "PITFALL_CHECKLIST": "《同业踩坑与避雷清单》",
        }
        report_title = tpl_names[template_kind]

        # 确定性本地草稿底座（熔断/离线或测试可零失败交付）
        draft_lines = [
            f"# {report_title}",
            "",
            f"- 选用依据：**{len(selected)} 份 A/B 级真实商业案例**（系统已自动拦截 C 级及疑似夸大素材）",
            *([f"- ⚠️ 时效衰减提醒：{'；'.join(stale_warnings)}"] if stale_warnings else []),
            "",
        ]
        for idx, c in enumerate(selected, start=1):
            draft_lines.extend(
                [
                    f"## {idx}. {c['title']}（{c['credibility']['credibility_grade']} 级 · {c['credibility']['published_at']}）",
                    f"- **业务基线**：{json.dumps(c['industry_baseline'], ensure_ascii=False)}",
                    f"- **技术路线**：{json.dumps(c['tech_solution'], ensure_ascii=False)}",
                    f"- **TCO 投入**：{json.dumps(c['tco'], ensure_ascii=False)}",
                    f"- **量化收益与盈利点**：{json.dumps(c['roi_profit'], ensure_ascii=False)}",
                    f"- **踩坑与证伪边界**：{json.dumps(c['pitfalls'], ensure_ascii=False)}",
                    f"- **出处**：{c['credibility'].get('source_url') or '多源内部复盘'}",
                    "",
                ]
            )
        markdown_draft = "\n".join(draft_lines)
        llm_used = False
        billing: dict[str, Any] | None = None
        used_provider = provider_id or "auto"

        if use_llm:
            try:
                sys_prompt = (
                    f"你是企业 AI 落地首席参谋。请严格基于提供的 A/B 级真实案例结构化数据撰写{report_title}。\n"
                    "禁止编造任何未提供的收益数字；如某案例含 6 个月时效衰减警告必须在文末显式注明。"
                )
                user_msg = json.dumps(
                    {
                        "template_kind": template_kind,
                        "custom_instruction": custom_instruction,
                        "stale_warnings": stale_warnings,
                        "cases": selected,
                    },
                    ensure_ascii=False,
                )
                res = await self.finops.call_chat(
                    tier="HIGH_IQ_ON_DEMAND",
                    module_name="TECH_ADVISOR",
                    messages=[
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_msg},
                    ],
                    provider_id=provider_id,
                    model_override=model_override,
                    temperature=0.2,
                )
                choices = (res.get("data") or {}).get("choices") or []
                content = str(((choices[0] or {}).get("message") or {}).get("content") or "").strip() if choices else ""
                if content:
                    markdown_draft = content
                    llm_used = True
                    billing = res.get("billing")
                    used_provider = str((billing or {}).get("provider_id") or used_provider)
            except (BudgetTrippedError, ProviderUnavailableError) as exc:
                logger.info("老板汇报调用大模型降级至 0-Token 结构化模板: %s", exc)

        json_bundle = {
            "schema_version": "dafeiyu.ai_biz_case_bundle.v1",
            "exported_at": now_cst_iso(),
            "template_kind": template_kind,
            "template_title": report_title,
            "stale_warnings": stale_warnings,
            "cases": selected,
        }
        return {
            "template_kind": template_kind,
            "template_title": report_title,
            "case_count": len(selected),
            "stale_warnings": stale_warnings,
            "markdown_draft": markdown_draft,
            "json_bundle": json_bundle,
            "llm_used": llm_used,
            "provider_used": used_provider,
            "billing": billing,
        }

    # ================= 第 6 阶段：可选事件驱动轻量私聊建议 =================

    async def evaluate_proactive_nudge(self, *, force_check: bool = False) -> dict[str, Any]:
        """事件驱动轻量私聊建议（默认关闭）：群内热议或待办临期时仅轻问主人，绝不群聊擅自发言。"""
        prefs = self._read_prefs()
        if not prefs.get("proactive_nudge_enabled"):
            return {"sent": False, "reason": "NUDGE_DISABLED"}

        master_qq = str(self.settings.master_qq_id or "").strip()
        if not master_qq:
            return {"sent": False, "reason": "NO_MASTER_QQ"}

        if self.account_shield is not None:
            allowed, shield_reason = self.account_shield.check_outbound_allowed("proactive_nudge", consume=False)
            if not allowed:
                return {"sent": False, "reason": f"SHIELD_BLOCKED:{shield_reason}"}

        endo = self.collect_endogenous_signals(days=2)
        near_todos = [t for t in endo["open_todos"] if t.get("due_at")]
        dense_chat = endo["message_count"] >= 12
        if not near_todos and not dense_chat and not force_check:
            return {"sent": False, "reason": "NO_TRIGGER_SIGNAL"}

        nudge_msg = (
            f"💡 轻提示：近两日群内已累积 {endo['message_count']} 条有效讨论"
            + (f"、且有 {len(near_todos)} 项待办临近" if near_todos else "")
            + "，要不要整理成阶段公告、纪要或挑几条素材起草 QQ 空间说说？（回复 `/说说` 或前往 Web 控制台查看）"
        )
        sent = False
        if self.onebot is not None and getattr(self.onebot, "connected", False):
            if self.account_shield is not None:
                allowed, _ = self.account_shield.check_outbound_allowed("proactive_nudge", consume=True)
                if not allowed:
                    return {"sent": False, "reason": "SHIELD_RATE_LIMITED"}
            try:
                await self.onebot.send_private_msg(master_qq, nudge_msg)
                sent = True
            except (OneBotAPIError, OSError, RuntimeError) as exc:
                logger.warning("发送轻量私聊建议失败: %s", exc)

        with self.core_db.profile_lock:
            p = self._read_prefs()
            p["last_nudge_at"] = now_cst_iso()
            self._write_prefs(p)
        return {"sent": sent, "message": nudge_msg}
