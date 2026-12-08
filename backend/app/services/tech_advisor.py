"""Phase 7 双模技术顾问引擎（伴随副驾驶 Co-pilot + 系统自知与脱敏指标架构师）。"""

from __future__ import annotations

import ctypes
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import text

from app.adapters.onebot_v11 import OneBotV11Adapter
from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_PROFILE_ID
from app.gateway.budget_repo import ensure_today_budget
from app.gateway.finops_breaker import (
    BudgetTrippedError,
    FinOpsGateway,
    ProviderUnavailableError,
)
from app.memory.injector import ShortTermWindowStore
from app.pipeline.contracts import ApprovalRequiredError
from app.pipeline.text_utils import TokenEstimator, dir_size_bytes, now_cst_iso

logger = logging.getLogger(__name__)

_SECRET_LIKE_RE = re.compile(r"\b(?:sk|zp|ghp|xoxb|AIza)[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^\s:@/]+:[^\s@/]+@")
_SENSITIVE_KV_RE = re.compile(
    r"(?im)\b(api_key|secret_key|password|access_token|jwt_secret|onebot_access_token)\s*([:=])\s*[^\s,;\"']+"
)
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:[\\/][^\s\"'<>|]+")
_UNIX_APP_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:app|root|home|Users|var|etc)/[^\s\"'<>|]+")

_CORE_SELF_SKELETON = (
    "【大肥鱼（Dafeiyu）V2.0 系统自知核心架构骨架（向后兼容 V1.0）】\n"
    "1. 技术底座：Python 3.12 + FastAPI + SQLAlchemy Core(SQLite WAL/FULL/FK) + sqlite-vec + FTS5/jieba + APScheduler + React 19/Vite/Tailwind。\n"
    "2. 三库物理隔离：core.db（26张核心业务表+v_public_published_docs只读视图）、kb_public_vec.db（群公开向量）、kb_private_vec.db（主人私密向量）。\n"
    "3. 五段解耦管线：Parser -> Cleaner -> Chunker -> Embedder(DualTrackEmbedder/影子重索引) -> Retriever/Reranker(NoOp/RRF/RemoteAPI；PublicRetriever禁触私密向量库)。\n"
    "4. 六大域核心表：域1隔离(agents/group_profiles/agent_kb_mount)、域2原始湖(member_identities/raw_messages/raw_attachments)、"
    "域3知识资产(kb_documents/kb_doc_versions/kb_chunks/kb_chunks_fts/golden_queries/vector_index_registry)、"
    "域4记忆(core_memories/core_memory_versions/memory_proposals/short_term_sessions/entity_relations)、"
    "域5群务风控(todos/group_action_proposals/moderation_rules)、域6同步与FinOps(external_sync_mappings/async_jobs/model_providers/finops_usage_logs/finops_daily_budget)及知识图谱/军火库支撑表。\n"
    "5. V2 核心能力：六平台卡片解包与多模态安全解析、长截图重叠切图拼合、GitHub/MD 零遗漏军火库引擎、Dual-Track 实体关系图谱、四合一零模拟白盒实验室（X光机/对照沙盒/真实诊断案例/Agent决策回放与余弦直觉）、全站悬浮智能体（WEB_COPILOT 隔离与断网0-Token只读故障诊断）。\n"
    "6. 六条代码铁律：双向量库物理连接隔离；0-Token模块禁import LLM/HTTP；同源双轨PRIVATE_NOTE硬路由；群出口严禁泄露私密/预算；五段契约解耦；密钥仅存.env。\n"
    "7. 资源目标：无GPU轻量容器化（2核2G友好），迁移 ./data 与 .env 即可平滑上云。"
)

_DOC_ROUTING_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("schema.sql", ("表", "字段", "schema", "ddl", "索引", "fts", "sql", "外键", "库", "向量表", "迁移")),
    (
        "dafeiyu_v2_engineering_blueprint.md",
        ("v2", "架构", "蓝图", "白盒", "实验室", "悬浮", "重排", "rerank", "图谱", "军火库", "多模态", "阶段", "phase"),
    ),
    (
        "dafeiyu_v2_prd_baseline.md",
        ("v2", "需求", "fr-", "ac-", "验收", "实验室", "悬浮智能体", "只读诊断", "治理清单", "解包"),
    ),
    (
        "dafeiyu_v2_feasibility_and_preflight.md",
        ("可行性", "预检", "preflight", "防翻车", "内存", "磁盘", "docker", "降级"),
    ),
    (
        "dafeiyu_v1_engineering_blueprint.md",
        ("架构", "蓝图", "云", "部署", "docker", "轻量化", "管线", "rerank", "插件", "影子重索引", "phase"),
    ),
    (
        "dafeiyu_v1_prd_baseline.md",
        ("需求", "fr-", "ac-", "验收", "功能", "群管", "熔断", "看板", "顾问", "时期"),
    ),
    ("DEV_LOG.md", ("版本", "adr", "决策", "坑点", "日志", "基线", "历史", "兼容")),
)


class TechAdvisorService:
    """实现 Phase 7 模式 A（按需 Co-pilot 副驾驶）与模式 B（系统自知 + 脱敏指标架构师）。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        settings: Settings,
        finops_gateway: FinOpsGateway,
        window_store: ShortTermWindowStore,
        onebot_adapter: OneBotV11Adapter | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.finops = finops_gateway
        self.window_store = window_store
        self.onebot = onebot_adapter
        self.estimator = getattr(finops_gateway, "estimator", None) or TokenEstimator()

    @staticmethod
    def _sanitize_text(raw: str) -> str:
        text_val = _SECRET_LIKE_RE.sub("[REDACTED_KEY]", raw)
        text_val = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", text_val)
        text_val = _URL_CRED_RE.sub(r"\1[REDACTED_AUTH]@", text_val)
        text_val = _SENSITIVE_KV_RE.sub(r"\1\2[REDACTED_SECRET]", text_val)
        text_val = _WIN_PATH_RE.sub("[REDACTED_PATH]", text_val)
        text_val = _UNIX_APP_PATH_RE.sub("[REDACTED_PATH]", text_val)
        return text_val

    @staticmethod
    def _read_process_rss_bytes() -> tuple[int | None, str]:
        """跨平台只读采集进程内存 RSS（Linux /proc -> psutil -> Windows API -> resource）。"""
        proc_status = Path("/proc/self/status")
        if proc_status.exists():
            try:
                for line in proc_status.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("VmRSS:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            return int(parts[1]) * 1024, "procfs"
            except OSError as exc:
                logger.debug("读取 /proc/self/status RSS 失败: %s", exc)

        try:
            import psutil  # type: ignore[import-not-found]

            rss = int(psutil.Process().memory_info().rss)
            return rss, "psutil"
        except (ImportError, OSError, AttributeError) as exc:
            logger.debug("psutil 采集 RSS 跳过: %s", exc)

        if sys.platform == "win32":
            try:
                class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                    _fields_ = [
                        ("cb", ctypes.c_ulong),
                        ("PageFaultCount", ctypes.c_ulong),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                    ]

                counters = _PROCESS_MEMORY_COUNTERS()
                counters.cb = ctypes.sizeof(counters)
                handle = ctypes.windll.kernel32.GetCurrentProcess()
                if ctypes.windll.psapi.GetProcessMemoryInfo(
                    handle, ctypes.byref(counters), counters.cb
                ):
                    return int(counters.WorkingSetSize), "win32_psapi"
            except (AttributeError, OSError, ValueError) as exc:
                logger.debug("win32_psapi 采集 RSS 跳过: %s", exc)
        else:
            try:
                import resource

                rss_kb = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
                factor = 1 if sys.platform == "darwin" else 1024
                return rss_kb * factor, "resource"
            except (ImportError, OSError, ValueError) as exc:
                logger.debug("resource 采集 RSS 跳过: %s", exc)

        return None, "unavailable"

    def collect_sanitized_metrics(self) -> dict[str, Any]:
        """纯 0-Token 只读采集系统脱敏运行指标快照（严禁包含密钥、绝对路径、明文私密内容或日预算上限）。"""
        with self.core_db.session() as session:
            raw_rows = session.execute(
                text("SELECT status, COUNT(*) AS cnt FROM raw_messages GROUP BY status")
            ).mappings().all()
            att_rows = session.execute(
                text(
                    "SELECT parse_status, COUNT(*) AS cnt FROM raw_attachments GROUP BY parse_status"
                )
            ).mappings().all()
            doc_rows = session.execute(
                text(
                    "SELECT visibility_scope, status, COUNT(*) AS cnt, "
                    "COALESCE(SUM(CASE WHEN doc_kind = 'TOPIC_DIGEST' THEN 1 ELSE 0 END), 0) AS digest_cnt "
                    "FROM kb_documents GROUP BY visibility_scope, status"
                )
            ).mappings().all()
            phase_doc_rows = session.execute(
                text(
                    "SELECT phase, COUNT(*) AS cnt FROM kb_documents "
                    "WHERE status = 'PUBLISHED' GROUP BY phase"
                )
            ).mappings().all()
            chunk_rows = session.execute(
                text(
                    "SELECT visibility_scope, chunk_strategy_version, COUNT(*) AS cnt, "
                    "COALESCE(SUM(token_count), 0) AS total_tokens "
                    "FROM kb_chunks WHERE is_active = 1 "
                    "GROUP BY visibility_scope, chunk_strategy_version"
                )
            ).mappings().all()
            vec_rows = session.execute(
                text(
                    "SELECT visibility_scope, embed_model_id, embed_dim, index_generation, chunk_count "
                    "FROM vector_index_registry WHERE status = 'ACTIVE' ORDER BY visibility_scope ASC"
                )
            ).mappings().all()
            gq_stats = session.execute(
                text(
                    "SELECT COUNT(*) AS total_count, "
                    "SUM(CASE WHEN last_run_score IS NOT NULL THEN 1 ELSE 0 END) AS evaluated_count, "
                    "ROUND(AVG(last_run_score), 4) AS avg_last_score, "
                    "MAX(last_run_at) AS last_run_at "
                    "FROM golden_queries"
                )
            ).mappings().first()
            prof = session.execute(
                text(
                    "SELECT active_phase, inherited_phases_json, scene_template "
                    "FROM group_profiles WHERE id = :pid LIMIT 1"
                ),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()

        try:
            inherited = json.loads(str(prof["inherited_phases_json"] or "[]")) if prof else []
        except ValueError:
            inherited = []

        db_bytes = dir_size_bytes(self.settings.db_dir)
        att_bytes = dir_size_bytes(self.settings.raw_attachments_dir)
        md_bytes = dir_size_bytes(self.settings.markdown_vault_dir)
        bak_bytes = dir_size_bytes(self.settings.backups_dir)
        total_disk = db_bytes + att_bytes + md_bytes + bak_bytes
        rss_bytes, rss_src = self._read_process_rss_bytes()

        finops_30d = self.finops.get_summary(days=30)
        today_budget = finops_30d.get("today_budget") or {}
        modules_30d = [
            {
                "module_name": str(m.get("module_name") or ""),
                "calls": int(m.get("call_count") or m.get("calls") or 0),
                "total_tokens": int(m.get("total_tokens") or 0),
                "cost_cny": round(float(m.get("cost_cny") or 0.0), 6),
            }
            for m in (finops_30d.get("period_modules") or [])
        ]

        return {
            "collected_at": now_cst_iso(),
            "runtime": {
                "app_version": self.settings.app_version,
                "active_phase": str(prof["active_phase"]) if prof else "INCUBATION",
                "inherited_phases": inherited if isinstance(inherited, list) else [],
                "scene_template": str(prof["scene_template"]) if prof else "PROJECT_INCUBATION",
                "onebot_connected": bool(self.onebot.connected) if self.onebot else False,
                "budget_tripped": bool(today_budget.get("is_tripped", False)),
            },
            "raw_messages_by_status": {str(r["status"]): int(r["cnt"]) for r in raw_rows},
            "raw_attachments_by_parse_status": {
                str(r["parse_status"]): int(r["cnt"]) for r in att_rows
            },
            "kb_documents_summary": [dict(r) for r in doc_rows],
            "published_docs_by_phase": {str(r["phase"]): int(r["cnt"]) for r in phase_doc_rows},
            "active_chunks_distribution": [dict(r) for r in chunk_rows],
            "active_vector_indices": [dict(r) for r in vec_rows],
            "disk_usage": {
                "db_mb": round(db_bytes / (1024 * 1024), 3),
                "raw_attachments_mb": round(att_bytes / (1024 * 1024), 3),
                "markdown_vault_mb": round(md_bytes / (1024 * 1024), 3),
                "backups_mb": round(bak_bytes / (1024 * 1024), 3),
                "total_mb": round(total_disk / (1024 * 1024), 3),
            },
            "process_memory": {
                "rss_mb": round(rss_bytes / (1024 * 1024), 2) if rss_bytes is not None else None,
                "source": rss_src,
            },
            "golden_queries_summary": {
                "total_count": int(gq_stats["total_count"] or 0) if gq_stats else 0,
                "evaluated_count": int(gq_stats["evaluated_count"] or 0) if gq_stats else 0,
                "avg_last_score": (
                    float(gq_stats["avg_last_score"])
                    if gq_stats and gq_stats["avg_last_score"] is not None
                    else None
                ),
                "last_run_at": str(gq_stats["last_run_at"])
                if gq_stats and gq_stats["last_run_at"]
                else None,
            },
            "finops_30d_modules": modules_30d,
        }

    def _split_doc_sections(self, filename: str) -> list[dict[str, str]]:
        doc_path = self.settings.docs_dir / filename
        if not doc_path.exists() or not doc_path.is_file():
            return []
        try:
            raw = doc_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []
        cleaned = self._sanitize_text(raw)

        sections: list[dict[str, str]] = []
        if filename == "schema.sql":
            blocks = re.split(r"(?=-- 域 \d+：)", cleaned)
            for idx, blk in enumerate(blocks):
                part = blk.strip()
                if not part:
                    continue
                first_line = part.splitlines()[0].lstrip("- ").strip()[:60]
                sections.append(
                    {
                        "doc_name": f"docs/{filename}",
                        "section_title": first_line or f"Schema 片段 {idx + 1}",
                        "content": part,
                    }
                )
            return sections

        blocks = re.split(r"(?m)^(?=## )", cleaned)
        for idx, blk in enumerate(blocks):
            part = blk.strip()
            if not part:
                continue
            first_line = part.splitlines()[0].lstrip("# ").strip()[:80]
            sections.append(
                {
                    "doc_name": f"docs/{filename}",
                    "section_title": first_line or f"章节 {idx + 1}",
                    "content": part,
                }
            )
        return sections

    def _select_self_knowledge_sections(self, question: str) -> list[dict[str, str]]:
        q_low = question.lower()
        target_files: list[str] = []
        for fname, kws in _DOC_ROUTING_KEYWORDS:
            if any(k in q_low for k in kws):
                target_files.append(fname)
        if not target_files:
            target_files = [
                "dafeiyu_v2_engineering_blueprint.md",
                "dafeiyu_v2_prd_baseline.md",
                "dafeiyu_v1_engineering_blueprint.md",
                "DEV_LOG.md",
            ]

        ranked: list[tuple[int, dict[str, str]]] = []
        q_tokens = [tok for tok in re.findall(r"[a-zA-Z0-9_-]{2,}|[\u4e00-\u9fff]{2,}", q_low)]
        for fname in target_files:
            for sec in self._split_doc_sections(fname):
                title_low = sec["section_title"].lower()
                body_low = sec["content"][:1500].lower()
                score = sum(3 if t in title_low else (1 if t in body_low else 0) for t in q_tokens)
                ranked.append((score, sec))
        ranked.sort(key=lambda item: item[0], reverse=True)
        return [sec for _score, sec in ranked[:6]]

    def _compute_input_cap(self) -> int:
        budget = ensure_today_budget(self.core_db, self.settings, clock=self.finops._clock)
        per_call_cap = int(budget.get("per_call_token_cap") or 32000)
        if per_call_cap <= 1850:
            return min(16000, max(350, int(per_call_cap * 0.8)))
        return min(16000, max(1200, int(per_call_cap * 0.65)))

    @staticmethod
    def _extract_chat_text(resp: dict[str, Any]) -> str:
        data = resp.get("data") or {}
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            return str(choices[0].get("message", {}).get("content", "")).strip()
        return ""

    @staticmethod
    def _parse_copilot_json(raw_text: str) -> dict[str, Any]:
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return {
                    "cleaning_advice": str(parsed.get("cleaning_advice") or "").strip(),
                    "chunking_advice": str(parsed.get("chunking_advice") or "").strip(),
                    "dual_track_advice": str(parsed.get("dual_track_advice") or "").strip(),
                    "tags_and_topic_advice": parsed.get("tags_and_topic_advice") or {},
                    "principle_explanation": str(parsed.get("principle_explanation") or "").strip(),
                    "follow_up_answer": str(parsed.get("follow_up_answer") or "").strip(),
                }
        except ValueError:
            pass
        return {
            "cleaning_advice": "建议核对核心结论与数字精确度，删除口语冗余后再发布入库。",
            "chunking_advice": "短灵感建议 Target 300~450T / Overlap 60T；长技术文档建议 Target 650T / Overlap 100T。",
            "dual_track_advice": "如含个人偏好、报价或未公开判断，请拆分放入右侧私密批注区（PRIVATE_NOTE）。",
            "tags_and_topic_advice": {"suggested_topic": "", "suggested_tags": []},
            "principle_explanation": "RAG 将长文切分为独立语义切片后分别计算向量与 BM25 关键词分，边界干净、语义单一的切片召回率最高。",
            "follow_up_answer": raw_text.strip(),
        }

    def get_copilot_history(self, doc_key: str = "draft_new") -> dict[str, Any]:
        safe_key = doc_key.strip() or "draft_new"
        turns = self.window_store.load_history(session_type="WEB_COPILOT", target_id=safe_key)
        return {
            "session_key": self.window_store.build_session_key("WEB_COPILOT", safe_key),
            "turns": turns,
            "turn_count": len(turns),
        }

    def clear_copilot_history(self, doc_key: str = "draft_new") -> dict[str, Any]:
        safe_key = doc_key.strip() or "draft_new"
        skey = self.window_store.build_session_key("WEB_COPILOT", safe_key)
        return {"cleared": self.window_store.clear_session(skey), "session_key": skey}

    async def ask_copilot(
        self,
        *,
        explicit_trigger: bool,
        doc_key: str = "draft_new",
        question: str = "",
        title: str = "",
        public_content_md: str = "",
        private_note_md: str = "",
        visibility_scope: str = "PUBLIC_GROUP",
        doc_kind: str = "INSIGHT_CARD",
        topic_name: str = "",
        tags: list[str] | None = None,
        maturity_status: str = "DRAFT",
        chunk_strategy_id: str = "short_note_v1",
        chunk_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """模式 A：Web 伴随副驾驶（严守 explicit_trigger=True 懒加载门禁）。"""
        if explicit_trigger is not True:
            raise ApprovalRequiredError(
                "伴随副驾驶严禁自动后台偷跑 Token，必须由用户点击【请教大肥鱼】(explicit_trigger=true)触发"
            )

        safe_key = doc_key.strip() or "draft_new"
        skey = self.window_store.build_session_key("WEB_COPILOT", safe_key)
        history = self.window_store.load_history(session_type="WEB_COPILOT", target_id=safe_key)
        input_cap = self._compute_input_cap()

        sys_prompt = (
            "你是大肥鱼（Dafeiyu）系统的伴随式知识治理副驾驶（Co-pilot）。\n"
            "你必须严格输出合法 JSON 对象，字段必须包含：\n"
            '{"cleaning_advice": "清洗润色建议", "chunking_advice": "切片长度与Overlap建议", '
            '"dual_track_advice": "公开/私密双轨拆分安全警告", '
            '"tags_and_topic_advice": {"suggested_topic": "专题名", "suggested_tags": ["标签1"]}, '
            '"principle_explanation": "用1~2句通俗大白话解释背后RAG或数据库原理", '
            '"follow_up_answer": "针对本次具体问题的直接答复"}\n'
            "务必严守隐私边界：检测公开正文里是否混入报价、账号、个人主观判断等建议移至 PRIVATE_NOTE。"
        )
        draft_snippet = (
            f"标题: {title.strip() or '（未命名）'}\n"
            f"当前密级/类型/专题/成熟度: {visibility_scope} / {doc_kind} / {topic_name or '未填'} / {maturity_status}\n"
            f"标签: {', '.join(tags or []) or '无'}\n"
            f"当前切片策略: {chunk_strategy_id} {json.dumps(chunk_config or {}, ensure_ascii=False)}\n"
            f"公开正文片段:\n{public_content_md.strip()[:1600]}\n"
            f"私密批注片段:\n{private_note_md.strip()[:800]}"
        )
        user_q = question.strip() or "请结合当前文档草稿与切片配置，给出清洗、切片、双轨隐私拆分和归库建议。"
        user_content = self._sanitize_text(
            f"【当前工作台上下文】\n{draft_snippet}\n\n【主人本次请教】\n{user_q}"
        )

        kept_hist = list(history[-6:])
        while True:
            msgs = [{"role": "system", "content": sys_prompt}]
            for t in kept_hist:
                msgs.append(
                    {
                        "role": "assistant" if t.get("role") == "assistant" else "user",
                        "content": str(t.get("content") or "")[:600],
                    }
                )
            msgs.append({"role": "user", "content": user_content})
            if self.estimator.count_messages(msgs) <= input_cap:
                break
            if kept_hist:
                kept_hist.pop(0)
            elif len(user_content) > 600:
                user_content = user_content[: max(300, int(len(user_content) * 0.7))]
            else:
                break

        try:
            resp = await self.finops.call_chat(
                tier="HIGH_IQ_ON_DEMAND",
                module_name="TECH_ADVISOR",
                messages=msgs,
                group_id="",
            )
            raw_text = self._sanitize_text(self._extract_chat_text(resp))
            advice = self._parse_copilot_json(raw_text)
            billing = resp.get("billing")
            compact_reply = advice.get("follow_up_answer") or advice.get("cleaning_advice") or raw_text[:400]
            self.window_store.append_turn_pair(
                session_type="WEB_COPILOT",
                target_id=safe_key,
                user_content=f"[请教] {user_q[:240]}",
                assistant_content=compact_reply[:800],
                sender_id="web_admin",
                sender_name="主人",
            )
            updated_turns = self.window_store.load_history(
                session_type="WEB_COPILOT", target_id=safe_key
            )
            return {
                "advice": advice,
                "session_key": skey,
                "history_turns": updated_turns,
                "billing": billing,
                "degraded": False,
                "degraded_reason": None,
            }
        except (BudgetTrippedError, ProviderUnavailableError) as exc:
            safe_exc = self._sanitize_text(str(exc))
            char_len = len(public_content_md.strip())
            est_toks = self.estimator.count_text(public_content_md)
            fallback_advice = {
                "cleaning_advice": f"当前文本约 {char_len} 字 / {est_toks} Tokens；已触发离线 0-Token 规则建议：保留明确结论与背景事实，移除水话。",
                "chunking_advice": (
                    "文本较长建议选用 long_doc_v1（Target 650 / Overlap 100）。"
                    if est_toks > 600
                    else "文本偏短建议选用 short_note_v1（Target 380 / Overlap 60）。"
                ),
                "dual_track_advice": "若公开正文包含成本底价、内部复盘或联系方式，请手动拆分到右侧私密批注区。",
                "tags_and_topic_advice": {"suggested_topic": topic_name or "", "suggested_tags": tags or []},
                "principle_explanation": "向量检索依赖单段切片语义纯度，混入无关上下文会稀释相似度得分。",
                "follow_up_answer": f"当前模型服务暂不可用或预算受限（{safe_exc}），已为您切换本地 0-Token 规则建议。",
            }
            return {
                "advice": fallback_advice,
                "session_key": skey,
                "history_turns": history,
                "billing": None,
                "degraded": True,
                "degraded_reason": safe_exc,
            }

    def get_architect_history(self, session_id: str = "main") -> dict[str, Any]:
        safe_sid = session_id.strip() or "main"
        turns = self.window_store.load_history(session_type="WEB_ARCHITECT", target_id=safe_sid)
        return {
            "session_key": self.window_store.build_session_key("WEB_ARCHITECT", safe_sid),
            "turns": turns,
            "turn_count": len(turns),
        }

    def clear_architect_history(self, session_id: str = "main") -> dict[str, Any]:
        safe_sid = session_id.strip() or "main"
        skey = self.window_store.build_session_key("WEB_ARCHITECT", safe_sid)
        return {"cleared": self.window_store.clear_session(skey), "session_key": skey}

    async def ask_architect(
        self,
        *,
        question: str,
        session_type: Literal["WEB_ARCHITECT", "QQ_PRIVATE"] = "WEB_ARCHITECT",
        target_id: str = "main",
        include_metrics: bool = True,
    ) -> dict[str, Any]:
        """模式 B：系统自知 + 实时脱敏运行指标架构师（Web /advisor 与 QQ 私聊 /顾问 共用）。"""
        cleaned_q = question.strip() or "请结合当前系统指标快照与架构基线，分析当前系统运行状态与下一步优化重点。"
        safe_tid = target_id.strip() or "main"
        skey = self.window_store.build_session_key(session_type, safe_tid)
        history = self.window_store.load_history(session_type=session_type, target_id=safe_tid)

        metrics_snapshot = self.collect_sanitized_metrics() if include_metrics else None
        raw_sections = self._select_self_knowledge_sections(cleaned_q)
        input_cap = self._compute_input_cap()

        skeleton_budget = min(3000, max(500, int(input_cap * 0.45)))
        skeleton_text = _CORE_SELF_SKELETON
        while (
            self.estimator.count_text(skeleton_text) > skeleton_budget
            and len(skeleton_text) > 200
        ):
            skeleton_text = skeleton_text[: int(len(skeleton_text) * 0.8)]

        metrics_text = (
            self._sanitize_text(json.dumps(metrics_snapshot, ensure_ascii=False))
            if metrics_snapshot is not None
            else "（本次未请求指标快照）"
        )
        base_system = (
            "你是大肥鱼（Dafeiyu）系统的专属资深技术架构顾问。\n"
            "你必须严格基于以下系统自知文档骨架、按需章节与脱敏指标回答，给出数据驱动、可直接落地的工程与轻量化云端部署建议；"
            "严禁编造不存在的表或密钥，不得建议打破 6 条代码铁律。\n\n"
            f"{skeleton_text}\n\n"
            f"【实时脱敏运行指标快照】\n{metrics_text}"
        )

        def _assemble(
            hist_slice: list[dict[str, Any]], doc_chunks: list[dict[str, str]]
        ) -> list[dict[str, str]]:
            if doc_chunks:
                docs_part = "\n\n【按需挂载系统自知文档节选】\n" + "\n\n---\n".join(
                    f"[{s['doc_name']} | {s['section_title']}]\n{s['content']}"
                    for s in doc_chunks
                )
            else:
                docs_part = ""
            msgs: list[dict[str, str]] = [{"role": "system", "content": f"{base_system}{docs_part}"}]
            for t in hist_slice:
                msgs.append(
                    {
                        "role": "assistant" if t.get("role") == "assistant" else "user",
                        "content": str(t.get("content") or ""),
                    }
                )
            msgs.append({"role": "user", "content": cleaned_q})
            return msgs

        # 装配与逐级裁剪：先压历史，再逐段裁 doc 片段并二分截断尾段，确保严格 <= input_cap
        kept_hist = list(history[-6:])
        mounted_secs: list[dict[str, str]] = []
        base_tokens = self.estimator.count_messages(_assemble([], []))
        if base_tokens > input_cap:
            # 极端窄 Cap 场景先缩减 metrics_text 再缩 skeleton
            metrics_text = metrics_text[: min(len(metrics_text), 400)]
            base_system = (
                f"你是大肥鱼技术架构顾问。\n{skeleton_text[:600]}\n指标:{metrics_text}"
            )

        for sec in raw_sections:
            trial = [*mounted_secs, dict(sec)]
            if self.estimator.count_messages(_assemble(kept_hist, trial)) <= input_cap:
                mounted_secs = trial
                continue
            # 尝试截短当前章节放进剩余 Token 配额
            trimmed = dict(sec)
            while (
                len(trimmed["content"]) > 240
                and self.estimator.count_messages(_assemble(kept_hist, [*mounted_secs, trimmed]))
                > input_cap
            ):
                trimmed["content"] = trimmed["content"][: int(len(trimmed["content"]) * 0.65)]
            if self.estimator.count_messages(_assemble(kept_hist, [*mounted_secs, trimmed])) <= input_cap:
                mounted_secs.append(trimmed)
            break

        while kept_hist and self.estimator.count_messages(_assemble(kept_hist, mounted_secs)) > input_cap:
            kept_hist.pop(0)

        while (
            mounted_secs
            and self.estimator.count_messages(_assemble(kept_hist, mounted_secs)) > input_cap
        ):
            mounted_secs.pop()

        final_msgs = _assemble(kept_hist, mounted_secs)
        used_tokens = self.estimator.count_messages(final_msgs)
        mounted_meta = [
            {"doc_name": s["doc_name"], "section_title": s["section_title"], "preview": s["content"][:280]}
            for s in mounted_secs
        ]

        try:
            resp = await self.finops.call_chat(
                tier="HIGH_IQ_ON_DEMAND",
                module_name="TECH_ADVISOR",
                messages=final_msgs,
                group_id="",
            )
            raw_answer = self._extract_chat_text(resp) or "当前自知文档已加载，请提供更具体的技术问题。"
            safe_answer = self._sanitize_text(raw_answer)
            self.window_store.append_turn_pair(
                session_type=session_type,
                target_id=safe_tid,
                user_content=cleaned_q,
                assistant_content=safe_answer,
                sender_id="web_admin" if session_type == "WEB_ARCHITECT" else safe_tid,
                sender_name="主人",
            )
            updated_turns = self.window_store.load_history(
                session_type=session_type, target_id=safe_tid
            )
            return {
                "answer_md": safe_answer,
                "session_key": skey,
                "history_turns": updated_turns,
                "mounted_doc_sections": mounted_meta,
                "metrics_snapshot": metrics_snapshot,
                "token_budget": {"used": used_tokens, "cap": input_cap},
                "billing": resp.get("billing"),
                "degraded": False,
                "degraded_reason": None,
            }
        except (BudgetTrippedError, ProviderUnavailableError) as exc:
            safe_exc = self._sanitize_text(str(exc))
            snap = metrics_snapshot or self.collect_sanitized_metrics()
            disk = snap["disk_usage"]
            rss = snap["process_memory"]
            gq = snap["golden_queries_summary"]
            degraded_md = (
                f"⚠️ **当前已切换至 0-Token 本地降级诊断报告**（原因：{safe_exc}）\n\n"
                f"- **当前时期**：`{snap['runtime']['active_phase']}`（继承：{snap['runtime']['inherited_phases'] or '无'}）\n"
                f"- **资源水位**：总磁盘 `{disk['total_mb']} MB`（DB `{disk['db_mb']} MB` / 附件 `{disk['raw_attachments_mb']} MB`），"
                f"进程 RSS `{rss['rss_mb']} MB`（来源 `{rss['source']}`）\n"
                f"- **黄金评测**：已评 `{gq['evaluated_count']}/{gq['total_count']}` 题，均分 `{gq['avg_last_score']}`\n"
                f"- **离线建议**：请检查模型 Key 配置或在 FinOps 控制台追加额度后重试。"
            )
            return {
                "answer_md": degraded_md,
                "session_key": skey,
                "history_turns": history,
                "mounted_doc_sections": mounted_meta,
                "metrics_snapshot": snap,
                "token_budget": {"used": used_tokens, "cap": input_cap},
                "billing": None,
                "degraded": True,
                "degraded_reason": safe_exc,
            }
