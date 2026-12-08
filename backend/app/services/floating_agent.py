"""Phase 12 全站悬浮智能体（Dafeiyu Web Copilot）编排服务。

设计约束（V2-FR-03）：
1. 独立窗口隔离：记忆窗口严格使用 session_type='WEB_COPILOT'，与 QQ_GROUP/QQ_PRIVATE/WEB_ARCHITECT 物理隔离；
2. 闲置 0-Token：仅在用户显式提问时触发，常规展示/诊断/盘点/页面导览全走 0-Token 本地引擎；
3. 断网与预算熔断保护：当 BudgetTrippedError / ProviderUnavailableError 发生或请求 offline_only=True 时，
   自动无缝回退到 floating_diagnostics.run_offline_diagnose，继续输出四段式故障定位与可跳转按钮；
4. 只读护栏与防泄密：绝不直接篡改知识库/预算/原始表，且所有输出均经过硬脱敏处理。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.vectors import PrivateVectorStore, PublicVectorStore
from app.gateway.budget_repo import ensure_today_budget
from app.gateway.finops_breaker import (
    BudgetTrippedError,
    FinOpsGateway,
    ProviderUnavailableError,
)
from app.memory.injector import ShortTermWindowStore
from app.services.floating_diagnostics import (
    audit_data_governance,
    build_page_guide,
    diagnose_fault,
    run_offline_diagnose,
    sanitize_diagnostic_text,
)
from app.services.tech_advisor import TechAdvisorService

_DEFAULT_COPILOT_TARGET = "global_floating"
_SESSION_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


class FloatingAgentService:
    """全站悬浮智能体：全局感知 + 只读故障诊断 + 数据治理盘点 + 0-Token 断网自愈。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        settings: Settings,
        finops: FinOpsGateway,
        window_store: ShortTermWindowStore,
        tech_advisor: TechAdvisorService,
        *,
        public_vec: PublicVectorStore | None = None,
        private_vec: PrivateVectorStore | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self.finops = finops
        self.window_store = window_store
        self.tech_advisor = tech_advisor
        self.public_vec = public_vec
        self.private_vec = private_vec

    @staticmethod
    def _normalize_target_id(session_id: str | None) -> str:
        raw = str(session_id or _DEFAULT_COPILOT_TARGET).strip()
        if not raw or not _SESSION_RE.match(raw):
            return _DEFAULT_COPILOT_TARGET
        return raw

    def get_status(self) -> dict[str, Any]:
        """0-Token 获取悬浮智能体当前就绪态与断网兜底能力状态。"""
        budget = ensure_today_budget(
            self.core_db, self.settings, clock=self.finops._clock
        )
        tripped = bool(budget.get("is_tripped"))
        return {
            "ready": True,
            "session_type": "WEB_COPILOT",
            "idle_zero_token": True,
            "read_only_guard": True,
            "offline_fallback_available": True,
            "budget_tripped": tripped,
            "budget_reason": budget.get("tripped_reason") or ("今日预算已熔断" if tripped else "预算正常"),
        }

    def get_history(self, session_id: str = _DEFAULT_COPILOT_TARGET) -> dict[str, Any]:
        """读取 WEB_COPILOT 隔离窗口的对话历史（0-Token）。"""
        tid = self._normalize_target_id(session_id)
        rows = self.window_store.load_history(session_type="WEB_COPILOT", target_id=tid)
        return {
            "session_type": "WEB_COPILOT",
            "session_key": self.window_store.build_session_key("WEB_COPILOT", tid),
            "turns": rows,
        }

    def clear_history(self, session_id: str = _DEFAULT_COPILOT_TARGET) -> dict[str, Any]:
        """清空 WEB_COPILOT 隔离窗口历史（绝不影响 QQ 会话与架构师看板）。"""
        tid = self._normalize_target_id(session_id)
        skey = self.window_store.build_session_key("WEB_COPILOT", tid)
        deleted = self.window_store.clear_session(skey)
        return {"cleared": deleted, "session_key": skey}

    def diagnose_system(
        self,
        *,
        query: str = "",
        target_id: str | None = None,
        current_route: str = "/",
    ) -> dict[str, Any]:
        """0-Token 执行四段式只读故障定位。"""
        return diagnose_fault(
            self.core_db,
            public_vec=self.public_vec,
            private_vec=self.private_vec,
            query=query,
            target_id=target_id,
            current_route=current_route,
        )

    def get_governance_audit(self, *, stale_days: int = 7) -> dict[str, Any]:
        """0-Token 执行全站数据治理只读盘点。"""
        return audit_data_governance(self.core_db, stale_days=stale_days)

    async def chat(
        self,
        question: str,
        *,
        session_id: str = _DEFAULT_COPILOT_TARGET,
        current_route: str = "/",
        page_context: dict[str, Any] | None = None,
        target_id: str | None = None,
        offline_only: bool = False,
        explicit_trigger: bool = True,
    ) -> dict[str, Any]:
        """显式触发全站悬浮智能体对话；熔断或离线时无缝切至 0-Token 诊断兜底。"""
        cleaned_q = str(question or "").strip()
        if not cleaned_q:
            raise ValueError("提问内容不能为空")
        if not explicit_trigger:
            raise ValueError("悬浮智能体严守闲置 0-Token 规范，必须由用户显式点击触发")

        tid = self._normalize_target_id(session_id)
        fault = self.diagnose_system(
            query=cleaned_q, target_id=target_id, current_route=current_route
        )
        governance = self.get_governance_audit()
        guide = build_page_guide(current_route, question=cleaned_q)

        # 如果显式要求断网/0-Token 模式，直接走本地只读诊断
        if offline_only:
            offline = run_offline_diagnose(
                self.core_db,
                public_vec=self.public_vec,
                private_vec=self.private_vec,
                question=cleaned_q,
                target_id=target_id,
                current_route=current_route,
                fallback_reason="已切换为 0-Token 本地只读诊断模式",
            )
            self.window_store.append_turn_pair(
                session_type="WEB_COPILOT",
                target_id=tid,
                user_content=cleaned_q,
                assistant_content=offline["answer"],
                sender_id="web_admin",
                sender_name="主人",
            )
            offline["session_key"] = self.window_store.build_session_key("WEB_COPILOT", tid)
            return offline

        # 装配脱敏系统度量、V2/V1 自知切片、只读诊断快照与页面上下文
        metrics = self.tech_advisor.collect_sanitized_metrics()
        sections = self.tech_advisor._select_self_knowledge_sections(cleaned_q)
        history = self.window_store.load_history(session_type="WEB_COPILOT", target_id=tid)
        ctx_json = json.dumps(
            {
                "current_route": guide["route"],
                "page_title": guide["page_title"],
                "page_context": page_context or {},
                "fault_snapshot": fault["sections"],
                "governance_summary": governance["summary_zh"],
                "metrics": metrics,
            },
            ensure_ascii=False,
        )
        sanitized_ctx = sanitize_diagnostic_text(ctx_json)
        doc_snippets = "\n\n".join(
            f"【{s.get('doc_name', 'docs')} / {s['section_title']}】\n{s['content'][:900]}"
            for s in sections[:4]
        )
        cap = self.tech_advisor._compute_input_cap()
        system_prompt = (
            "你是【大肥鱼 Dafeiyu V2 全站悬浮智能体 (Web Copilot)】，严格只读，绝不虚构数据或修改数据库。\n"
            "职责：1) 全局页面导航与术语白话导师；2) 基于只读诊断快照按四段式（①表/目录 ②卡点 ③根因 ④修复建议）排查故障；"
            "3) 给出只读数据治理建议。绝不泄露任何 API Key、Token 或本地敏感凭证。\n\n"
            f"当前页面与只读系统快照（已脱敏）：\n{sanitized_ctx[: min(2400, cap // 2)]}\n\n"
            f"命中项目自知文档：\n{doc_snippets[: max(400, cap - 2400)]}"
        )

        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        for turn in history[-4:]:
            role = "user" if turn["role"] == "USER" else "assistant"
            messages.append({"role": role, "content": str(turn["content"])[:500]})
        messages.append({"role": "user", "content": cleaned_q})

        try:
            resp = await self.finops.call_chat(
                tier="HIGH_IQ_ON_DEMAND",
                module_name="TECH_ADVISOR",
                messages=messages,
                group_id="",
            )
            raw_reply = self.tech_advisor._extract_chat_text(resp)
            answer_text = sanitize_diagnostic_text(raw_reply.strip())
            billing = resp.get("billing") or {}
            self.window_store.append_turn_pair(
                session_type="WEB_COPILOT",
                target_id=tid,
                user_content=cleaned_q,
                assistant_content=answer_text,
                sender_id="web_admin",
                sender_name="主人",
            )
            return {
                "answer": answer_text,
                "degraded": False,
                "zero_token_offline": False,
                "read_only": True,
                "session_type": "WEB_COPILOT",
                "session_key": self.window_store.build_session_key("WEB_COPILOT", tid),
                "provider_code": resp.get("provider_code") or billing.get("provider_code"),
                "model_name": resp.get("model_name") or billing.get("model_name"),
                "billing": billing,
                "fault_report": fault,
                "governance": governance,
                "page_guide": guide,
                "fix_actions": fault["fix_actions"],
            }
        except (BudgetTrippedError, ProviderUnavailableError) as exc:
            offline = run_offline_diagnose(
                self.core_db,
                public_vec=self.public_vec,
                private_vec=self.private_vec,
                question=cleaned_q,
                target_id=target_id,
                current_route=current_route,
                fallback_reason=str(exc),
            )
            self.window_store.append_turn_pair(
                session_type="WEB_COPILOT",
                target_id=tid,
                user_content=cleaned_q,
                assistant_content=offline["answer"],
                sender_id="web_admin",
                sender_name="主人",
            )
            offline["session_type"] = "WEB_COPILOT"
            offline["session_key"] = self.window_store.build_session_key("WEB_COPILOT", tid)
            return offline
