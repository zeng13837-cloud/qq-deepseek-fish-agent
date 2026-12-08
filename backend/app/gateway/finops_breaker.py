"""FinOps 四级省钱路由、主备 Failover、全口径计量与三道保险丝熔断网关。"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from sqlalchemy import text

from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_AGENT_ID
from app.gateway.budget_repo import (
    ensure_today_budget,
    get_cst_date_str,
    get_cst_iso,
    get_daily_module_breakdown,
)
from app.pipeline.text_utils import TokenEstimator

ModelTier = Literal["ECONOMY_FREE", "HIGH_IQ_ON_DEMAND", "EMBEDDING", "VLM"]
ModuleName = Literal[
    "SCREENING",
    "MULTIMODAL_PARSE",
    "EMBEDDING",
    "REINDEX",
    "QA_CREATION",
    "TECH_ADVISOR",
]

_ENV_TO_SETTINGS_ATTR: dict[str, str] = {
    "SILICONFLOW_API_KEY": "siliconflow_api_key",
    "DEEPSEEK_API_KEY": "deepseek_api_key",
    "ZHIPU_API_KEY": "zhipu_api_key",
    "BACKUP_LLM_API_KEY": "backup_llm_api_key",
    "OLLAMA_API_KEY": "ollama_api_key",
}
_ENV_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
_VALID_TIERS = frozenset({"ECONOMY_FREE", "HIGH_IQ_ON_DEMAND", "EMBEDDING", "VLM"})
_PROVIDER_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,47}$")


def is_local_or_lan_base_url(base_url: str) -> bool:
    """判断模型接口地址是否指向本机、Docker 宿主机或内网地址（自动绕过外网 HTTP_PROXY）。"""
    try:
        parsed = urlparse(str(base_url or "").strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in {"localhost", "host.docker.internal", "gateway.docker.internal"} or host.endswith(
        ".local"
    ):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return False


def validate_provider_base_url(raw_url: str) -> str:
    """规范化并校验兼容 OpenAI 的模型接口 Base URL。"""
    cleaned = str(raw_url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError("base_url 必须是以 http:// 或 https:// 开头的有效地址")
    return cleaned


def validate_api_key_env_var(env_var: str) -> str:
    """强制校验仅存环境变量名（禁止填入 sk- 等明文密钥）。"""
    cleaned = str(env_var or "").strip()
    if not _ENV_VAR_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            "api_key_env_var 必须是全大写环境变量名（如 OLLAMA_API_KEY），严禁填入真实密钥"
        )
    return cleaned


class BudgetTrippedError(RuntimeError):
    """触发三道保险丝（日金额/日Token/单次上限）时抛出，绝不阻塞 0-Token 录制。"""

    def __init__(self, reason: str, message: str, *, group_scoped: bool = False) -> None:
        super().__init__(f"[{reason}] {message}")
        self.reason = reason
        self.group_scoped = group_scoped


class GroupBudgetTrippedError(BudgetTrippedError):
    """单群日预算硬墙熔断异常（绝不连累全局变量、孵化群与主人私聊）。"""

    def __init__(self, group_id: str, reason: str, message: str) -> None:
        super().__init__(reason, message, group_scoped=True)
        self.group_id = group_id


class ProviderUnavailableError(RuntimeError):
    """主备模型链路全部不可用或均未配置有效 API Key 时抛出。"""


def resolve_provider_api_key(env_var_name: str, settings: Settings) -> str:
    """按变量名从 Settings 或环境变量解析密钥（严禁从数据库读密钥）。"""
    attr = _ENV_TO_SETTINGS_ATTR.get(env_var_name)
    if attr:
        return str(getattr(settings, attr, "") or "").strip()
    return os.environ.get(env_var_name, "").strip()


class FinOpsGateway:
    """统一模型路由、主备降级、全口径计费与三道保险丝网关。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        settings: Settings,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.core_db = core_db
        self.settings = settings
        self._has_custom_http_factory = http_client_factory is not None
        self._http_client_factory = http_client_factory or self._default_http_client
        self._clock = clock or (lambda: datetime.now(UTC))
        self.estimator = TokenEstimator()

    def _default_http_client(self, *, base_url: str = "") -> httpx.AsyncClient:
        if base_url and is_local_or_lan_base_url(base_url):
            return httpx.AsyncClient(
                timeout=httpx.Timeout(60.0, connect=5.0),
                proxy=None,
                trust_env=False,
            )
        proxy = self.settings.http_proxy.strip() or None
        return httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=10.0),
            proxy=proxy,
        )

    def _client_for_base_url(self, base_url: str) -> httpx.AsyncClient:
        if self._has_custom_http_factory:
            return self._http_client_factory()
        return self._default_http_client(base_url=base_url)

    def _preflight_and_resolve_providers(
        self,
        tier: ModelTier,
        module_name: ModuleName,
        estimated_input_tokens: int,
        group_id: str,
        *,
        preferred_provider_id: str | None = None,
        model_override: str | None = None,
    ) -> list[dict[str, Any]]:
        """毫秒级短事务校验三道保险丝并解析已配置 Key 的主备 Provider 链。"""
        budget = ensure_today_budget(self.core_db, self.settings, clock=self._clock)
        today_cst = budget["budget_date_cst"]
        now_iso = get_cst_iso(self._clock)

        per_call_cap = int(budget["per_call_token_cap"])
        if estimated_input_tokens > per_call_cap:
            self._log_usage_row(
                module_name=module_name,
                group_id=group_id,
                provider_id=None,
                model_name=tier,
                prompt_tokens=estimated_input_tokens,
                completion_tokens=0,
                cost_cny=0.0,
                usage_source="ESTIMATED",
                status="BUDGET_BLOCKED",
                latency_ms=0,
                budget_date_cst=today_cst,
                created_at=now_iso,
            )
            raise BudgetTrippedError(
                "PER_CALL_TOKEN_CAP",
                f"单次预估输入 {estimated_input_tokens} Tokens 超过单次硬上限 {per_call_cap}",
            )

        over_amt = float(budget["spent_amount_cny"]) >= float(budget["total_amount_limit_cny"])
        over_tok = int(budget["spent_tokens"]) >= int(budget["total_token_limit"])
        if budget["is_tripped"] or over_amt or over_tok:
            reason = str(budget.get("tripped_reason") or ("DAILY_AMOUNT_LIMIT" if over_amt else "DAILY_TOKEN_LIMIT"))
            if not budget["is_tripped"]:
                with self.core_db.session() as session:
                    session.execute(
                        text(
                            """
                            UPDATE finops_daily_budget
                            SET is_tripped = 1, tripped_reason = :r, tripped_at = :ts, updated_at = :ts
                            WHERE budget_date_cst = :d
                            """
                        ),
                        {"r": reason, "ts": now_iso, "d": today_cst},
                    )
            self._log_usage_row(
                module_name=module_name,
                group_id=group_id,
                provider_id=None,
                model_name=tier,
                prompt_tokens=estimated_input_tokens,
                completion_tokens=0,
                cost_cny=0.0,
                usage_source="ESTIMATED",
                status="BUDGET_BLOCKED",
                latency_ms=0,
                budget_date_cst=today_cst,
                created_at=now_iso,
            )
            raise BudgetTrippedError(reason, f"今日预算已触发熔断 ({reason})")

        # 单群日预算硬墙校验：仅针对配置了单群限额的群校验，触顶绝不修改全局 finops_daily_budget.is_tripped
        clean_gid = str(group_id or "").strip()
        if clean_gid:
            self._check_group_budget_wall(
                group_id=clean_gid,
                today_cst=today_cst,
                now_iso=now_iso,
                module_name=module_name,
                tier=tier,
                estimated_input_tokens=estimated_input_tokens,
            )

        with self.core_db.session() as session:
            all_rows = session.execute(
                text(
                    "SELECT * FROM model_providers WHERE is_enabled = 1 ORDER BY priority ASC"
                )
            ).mappings().all()

        by_id = {str(r["id"]): dict(r) for r in all_rows}
        tier_rows = [dict(r) for r in all_rows if r["tier"] == tier]
        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        max_len = max(1, int(self.settings.finops_max_failover_hops) + 1)
        cleaned_override = model_override.strip() if model_override and model_override.strip() else None

        if preferred_provider_id:
            pref = by_id.get(preferred_provider_id)
            if pref is None or str(pref["tier"]) != tier:
                raise ProviderUnavailableError(
                    f"指定的 {tier} 模型 Provider ({preferred_provider_id}) 不存在或未启用"
                )
            pref_key = resolve_provider_api_key(str(pref["api_key_env_var"]), self.settings)
            if not pref_key:
                raise ProviderUnavailableError(
                    f"指定的 {tier} 模型 Provider ({preferred_provider_id}) 尚未配置有效 API Key"
                )
            curr: dict[str, Any] | None = {
                **pref,
                "model_name": cleaned_override or pref["model_name"],
            }
            while curr is not None and len(chain) < max_len:
                pid = str(curr["id"])
                if pid in visited:
                    break
                visited.add(pid)
                api_key = resolve_provider_api_key(str(curr["api_key_env_var"]), self.settings)
                if api_key:
                    chain.append({**curr, "_resolved_api_key": api_key})
                fb_id = curr.get("fallback_provider_id")
                curr = by_id.get(str(fb_id)) if fb_id else None
        # 从优先级最高的主模型顺着 fallback_provider_id 构建链路，再补同 tier 其他可用备选
        elif tier_rows:
            curr = dict(tier_rows[0])
            if cleaned_override:
                curr["model_name"] = cleaned_override
            while curr is not None and len(chain) < max_len:
                pid = str(curr["id"])
                if pid in visited:
                    break
                visited.add(pid)
                api_key = resolve_provider_api_key(str(curr["api_key_env_var"]), self.settings)
                if api_key:
                    chain.append({**curr, "_resolved_api_key": api_key})
                fb_id = curr.get("fallback_provider_id")
                curr = by_id.get(str(fb_id)) if fb_id else None

        for candidate in tier_rows:
            if len(chain) >= max_len:
                break
            pid = str(candidate["id"])
            if pid in visited:
                continue
            visited.add(pid)
            api_key = resolve_provider_api_key(str(candidate["api_key_env_var"]), self.settings)
            if api_key:
                row_copy = dict(candidate)
                if cleaned_override and not chain:
                    row_copy["model_name"] = cleaned_override
                chain.append({**row_copy, "_resolved_api_key": api_key})

        if not chain:
            raise ProviderUnavailableError(
                f"层级 {tier} 当前没有配置有效 API Key 的可用模型 Provider"
            )
        return chain

    def _check_group_budget_wall(
        self,
        *,
        group_id: str,
        today_cst: str,
        now_iso: str,
        module_name: str,
        tier: str,
        estimated_input_tokens: int,
    ) -> None:
        with self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT dynamic_schema_json FROM group_profiles "
                    "WHERE qq_group_id = :gid AND id != 'GLOBAL_OWNER' LIMIT 1"
                ),
                {"gid": group_id},
            ).mappings().first()
            if prof is None or not prof["dynamic_schema_json"]:
                return
            try:
                dyn = json.loads(str(prof["dynamic_schema_json"]))
            except ValueError:
                return
            rt = dyn.get("_group_runtime") if isinstance(dyn, dict) else None
            if not isinstance(rt, dict):
                return
            amt_cap = rt.get("daily_amount_limit_cny")
            tok_cap = rt.get("daily_token_limit")
            if amt_cap is None and tok_cap is None:
                return

            usage_row = session.execute(
                text(
                    """
                    SELECT COALESCE(SUM(cost_cny), 0.0) AS spent_cny,
                           COALESCE(SUM(total_tokens), 0) AS spent_toks
                    FROM finops_usage_logs
                    WHERE budget_date_cst = :d
                      AND group_id = :gid
                      AND status IN ('SUCCESS', 'FAILOVER_SWITCHED')
                    """
                ),
                {"d": today_cst, "gid": group_id},
            ).mappings().one()

        spent_cny = float(usage_row["spent_cny"] or 0.0)
        spent_toks = int(usage_row["spent_toks"] or 0)
        tripped_reason = ""
        if amt_cap is not None and spent_cny >= float(amt_cap):
            tripped_reason = "GROUP_DAILY_AMOUNT_LIMIT"
        elif tok_cap is not None and (spent_toks >= int(tok_cap) or int(tok_cap) == 0):
            tripped_reason = "GROUP_DAILY_TOKEN_LIMIT"
        if tripped_reason:
            self._log_usage_row(
                module_name=module_name,
                group_id=group_id,
                provider_id=None,
                model_name=tier,
                prompt_tokens=estimated_input_tokens,
                completion_tokens=0,
                cost_cny=0.0,
                usage_source="ESTIMATED",
                status="BUDGET_BLOCKED",
                latency_ms=0,
                budget_date_cst=today_cst,
                created_at=now_iso,
            )
            raise GroupBudgetTrippedError(
                group_id,
                tripped_reason,
                f"群 {group_id} 触发单群预算硬墙 ({tripped_reason})，仅静默停用本群 AI 回复",
            )

    def _log_usage_row(
        self,
        *,
        module_name: str,
        group_id: str,
        provider_id: str | None,
        model_name: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_cny: float,
        usage_source: str,
        status: str,
        latency_ms: int,
        budget_date_cst: str,
        created_at: str,
    ) -> None:
        total_tokens = prompt_tokens + completion_tokens
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO finops_usage_logs (
                        id, agent_id, group_id, module_name, provider_id, model_name,
                        prompt_tokens, completion_tokens, total_tokens, cost_cny,
                        usage_source, status, latency_ms, budget_date_cst, created_at
                    ) VALUES (
                        :id, :agent_id, :group_id, :module_name, :provider_id, :model_name,
                        :pt, :ct, :tt, :cost, :src, :status, :lat, :bdate, :created_at
                    )
                    """
                ),
                {
                    "id": f"flog_{uuid.uuid4().hex[:16]}",
                    "agent_id": DEFAULT_AGENT_ID,
                    "group_id": group_id,
                    "module_name": module_name,
                    "provider_id": provider_id,
                    "model_name": model_name,
                    "pt": int(prompt_tokens),
                    "ct": int(completion_tokens),
                    "tt": int(total_tokens),
                    "cost": float(cost_cny),
                    "src": usage_source,
                    "status": status,
                    "lat": int(latency_ms),
                    "bdate": budget_date_cst,
                    "created_at": created_at,
                },
            )

    def _apply_budget_increment(
        self,
        *,
        cost_cny: float,
        total_tokens: int,
        today_cst: str,
        now_iso: str,
    ) -> None:
        with self.core_db.session() as session:
            session.execute(
                text(
                    """
                    UPDATE finops_daily_budget
                    SET spent_amount_cny = spent_amount_cny + :cost,
                        spent_tokens = spent_tokens + :toks,
                        updated_at = :now_iso
                    WHERE budget_date_cst = :today
                    """
                ),
                {"cost": cost_cny, "toks": total_tokens, "now_iso": now_iso, "today": today_cst},
            )
            row = session.execute(
                text("SELECT * FROM finops_daily_budget WHERE budget_date_cst = :today"),
                {"today": today_cst},
            ).mappings().one()
            total_amt = float(row["default_amount_limit_cny"]) + float(row["temp_extra_amount_cny"])
            total_toks = int(row["default_token_limit"]) + int(row["temp_extra_token_limit"])
            trip_reason: str | None = None
            if float(row["spent_amount_cny"]) >= total_amt:
                trip_reason = "DAILY_AMOUNT_LIMIT"
            elif int(row["spent_tokens"]) >= total_toks:
                trip_reason = "DAILY_TOKEN_LIMIT"

            if trip_reason:
                session.execute(
                    text(
                        """
                        UPDATE finops_daily_budget
                        SET is_tripped = 1, tripped_reason = :r, tripped_at = :now_iso, updated_at = :now_iso
                        WHERE budget_date_cst = :today
                        """
                    ),
                    {"r": trip_reason, "now_iso": now_iso, "today": today_cst},
                )

    def assert_budget_ready(
        self,
        *,
        module_name: ModuleName,
        estimated_tokens: int,
        group_id: str = "",
        tier_label: str = "ASR_CLOUD",
    ) -> None:
        """供多模态/ASR 等非聊天计费通道校验三道保险丝与单群预算硬墙。"""
        budget = ensure_today_budget(self.core_db, self.settings, clock=self._clock)
        today_cst = budget["budget_date_cst"]
        now_iso = get_cst_iso(self._clock)
        per_call_cap = int(budget["per_call_token_cap"])
        if estimated_tokens > per_call_cap:
            self._log_usage_row(
                module_name=module_name,
                group_id=group_id,
                provider_id=None,
                model_name=tier_label,
                prompt_tokens=estimated_tokens,
                completion_tokens=0,
                cost_cny=0.0,
                usage_source="ESTIMATED",
                status="BUDGET_BLOCKED",
                latency_ms=0,
                budget_date_cst=today_cst,
                created_at=now_iso,
            )
            raise BudgetTrippedError(
                "PER_CALL_TOKEN_CAP",
                f"单次预估 {estimated_tokens} Tokens 超过单次硬上限 {per_call_cap}",
            )
        over_amt = float(budget["spent_amount_cny"]) >= float(budget["total_amount_limit_cny"])
        over_tok = int(budget["spent_tokens"]) >= int(budget["total_token_limit"])
        if budget["is_tripped"] or over_amt or over_tok:
            reason = str(
                budget.get("tripped_reason")
                or ("DAILY_AMOUNT_LIMIT" if over_amt else "DAILY_TOKEN_LIMIT")
            )
            raise BudgetTrippedError(reason, f"今日预算已触发熔断 ({reason})")
        clean_gid = str(group_id or "").strip()
        if clean_gid:
            self._check_group_budget_wall(
                group_id=clean_gid,
                today_cst=today_cst,
                now_iso=now_iso,
                module_name=module_name,
                tier=tier_label,
                estimated_input_tokens=estimated_tokens,
            )

    def record_external_usage(
        self,
        *,
        module_name: ModuleName,
        group_id: str,
        model_name: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_cny: float,
        latency_ms: int,
    ) -> dict[str, Any]:
        """登记外部计费能力（如云端 ASR）到全口径流水表与日预算累加器。"""
        ensure_today_budget(self.core_db, self.settings, clock=self._clock)
        today_cst = get_cst_date_str(self._clock)
        now_iso = get_cst_iso(self._clock)
        total_tokens = max(0, int(prompt_tokens) + int(completion_tokens))
        norm_cost = round(max(0.0, float(cost_cny)), 6)
        self._log_usage_row(
            module_name=module_name,
            group_id=group_id,
            provider_id=None,
            model_name=model_name,
            prompt_tokens=max(0, int(prompt_tokens)),
            completion_tokens=max(0, int(completion_tokens)),
            cost_cny=norm_cost,
            usage_source="ESTIMATED",
            status="SUCCESS",
            latency_ms=max(0, int(latency_ms)),
            budget_date_cst=today_cst,
            created_at=now_iso,
        )
        self._apply_budget_increment(
            cost_cny=norm_cost,
            total_tokens=total_tokens,
            today_cst=today_cst,
            now_iso=now_iso,
        )
        return {
            "model_name": model_name,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cost_cny": norm_cost,
            "usage_source": "ESTIMATED",
            "status": "SUCCESS",
        }

    def _commit_success_charge(
        self,
        *,
        provider: dict[str, Any],
        module_name: ModuleName,
        group_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        usage_source: str,
        status: str,
        latency_ms: int,
    ) -> dict[str, Any]:
        """毫秒级短事务原子累加今日花销并在触顶时立即熔断。"""
        in_price = float(provider["input_price_per_1m_cny"])
        out_price = float(provider["output_price_per_1m_cny"])
        cost_cny = round(
            (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000.0,
            6,
        )
        total_tokens = prompt_tokens + completion_tokens
        today_cst = get_cst_date_str(self._clock)
        now_iso = get_cst_iso(self._clock)

        self._log_usage_row(
            module_name=module_name,
            group_id=group_id,
            provider_id=str(provider["id"]),
            model_name=str(provider["model_name"]),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_cny=cost_cny,
            usage_source=usage_source,
            status=status,
            latency_ms=latency_ms,
            budget_date_cst=today_cst,
            created_at=now_iso,
        )
        self._apply_budget_increment(
            cost_cny=cost_cny,
            total_tokens=total_tokens,
            today_cst=today_cst,
            now_iso=now_iso,
        )

        return {
            "provider_id": provider["id"],
            "model_name": provider["model_name"],
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cost_cny": cost_cny,
            "usage_source": usage_source,
            "status": status,
        }

    async def call_chat(
        self,
        *,
        tier: ModelTier,
        module_name: ModuleName,
        messages: list[dict[str, Any]],
        group_id: str = "",
        temperature: float = 0.2,
        max_tokens: int | None = None,
        provider_id: str | None = None,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        """调用对话/多模态模型，内置三道保险丝、429/5xx Failover 与全口径计量。"""
        est_prompt_tokens = self.estimator.count_messages(messages)
        chain = self._preflight_and_resolve_providers(
            tier=tier,
            module_name=module_name,
            estimated_input_tokens=est_prompt_tokens,
            group_id=group_id,
            preferred_provider_id=provider_id,
            model_override=model_override,
        )

        payload_template: dict[str, Any] = {
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload_template["max_tokens"] = max_tokens

        return await self._execute_with_failover(
            chain=chain,
            endpoint_suffix="/chat/completions",
            payload_template=payload_template,
            module_name=module_name,
            group_id=group_id,
            est_prompt_tokens=est_prompt_tokens,
            is_embedding=False,
        )

    async def call_embeddings(
        self,
        *,
        module_name: ModuleName,
        texts: list[str],
        group_id: str = "",
        provider_id: str | None = None,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        """调用嵌入向量模型，内置三道保险丝与 Failover 计量。"""
        est_prompt_tokens = sum(self.estimator.count_text(t) for t in texts)
        chain = self._preflight_and_resolve_providers(
            tier="EMBEDDING",
            module_name=module_name,
            estimated_input_tokens=est_prompt_tokens,
            group_id=group_id,
            preferred_provider_id=provider_id,
            model_override=model_override,
        )
        return await self._execute_with_failover(
            chain=chain,
            endpoint_suffix="/embeddings",
            payload_template={"input": texts},
            module_name=module_name,
            group_id=group_id,
            est_prompt_tokens=est_prompt_tokens,
            is_embedding=True,
        )

    async def _execute_with_failover(
        self,
        *,
        chain: list[dict[str, Any]],
        endpoint_suffix: str,
        payload_template: dict[str, Any],
        module_name: ModuleName,
        group_id: str,
        est_prompt_tokens: int,
        is_embedding: bool,
    ) -> dict[str, Any]:
        max_retries = max(0, int(self.settings.finops_max_retries_per_provider))
        failed_primary = False
        last_error = "未知调用失败"
        today_cst = get_cst_date_str(self._clock)

        for idx, provider in enumerate(chain):
            if idx > 0:
                failed_primary = True
            base_url = str(provider["base_url"]).rstrip("/")
            url = f"{base_url}{endpoint_suffix}"
            headers = {
                "Authorization": f"Bearer {provider['_resolved_api_key']}",
                "Content-Type": "application/json",
            }
            body = {**payload_template, "model": provider["model_name"]}

            async with self._client_for_base_url(base_url) as client:
                for attempt in range(max_retries + 1):
                    t0 = time.monotonic()
                    try:
                        resp = await client.post(url, headers=headers, json=body)
                        latency_ms = int((time.monotonic() - t0) * 1000)

                        if resp.status_code == 429:
                            last_error = f"{provider['provider_code']} HTTP 429 限流"
                            self._log_usage_row(
                                module_name=module_name,
                                group_id=group_id,
                                provider_id=str(provider["id"]),
                                model_name=str(provider["model_name"]),
                                prompt_tokens=0,
                                completion_tokens=0,
                                cost_cny=0.0,
                                usage_source="ESTIMATED",
                                status="HTTP_429_LIMIT",
                                latency_ms=latency_ms,
                                budget_date_cst=today_cst,
                                created_at=get_cst_iso(self._clock),
                            )
                            break  # 429 立即切备

                        if resp.status_code >= 500:
                            last_error = f"{provider['provider_code']} HTTP {resp.status_code}"
                            if attempt < max_retries:
                                await self._backoff_sleep(attempt)
                                continue
                            self._log_usage_row(
                                module_name=module_name,
                                group_id=group_id,
                                provider_id=str(provider["id"]),
                                model_name=str(provider["model_name"]),
                                prompt_tokens=0,
                                completion_tokens=0,
                                cost_cny=0.0,
                                usage_source="ESTIMATED",
                                status="API_ERROR",
                                latency_ms=latency_ms,
                                budget_date_cst=today_cst,
                                created_at=get_cst_iso(self._clock),
                            )
                            break

                        resp.raise_for_status()
                        data = resp.json()
                        usage_meta = self._extract_or_estimate_usage(
                            data=data,
                            est_prompt_tokens=est_prompt_tokens,
                            is_embedding=is_embedding,
                        )
                        charge_status = "FAILOVER_SWITCHED" if failed_primary else "SUCCESS"
                        billing = self._commit_success_charge(
                            provider=provider,
                            module_name=module_name,
                            group_id=group_id,
                            prompt_tokens=usage_meta["prompt_tokens"],
                            completion_tokens=usage_meta["completion_tokens"],
                            usage_source=usage_meta["usage_source"],
                            status=charge_status,
                            latency_ms=latency_ms,
                        )
                        return {"data": data, "billing": billing}
                    except (httpx.HTTPError, ValueError) as exc:
                        latency_ms = int((time.monotonic() - t0) * 1000)
                        last_error = f"{provider['provider_code']} 请求异常: {exc}"
                        if attempt < max_retries:
                            await self._backoff_sleep(attempt)
                            continue
                        self._log_usage_row(
                            module_name=module_name,
                            group_id=group_id,
                            provider_id=str(provider["id"]),
                            model_name=str(provider["model_name"]),
                            prompt_tokens=0,
                            completion_tokens=0,
                            cost_cny=0.0,
                            usage_source="ESTIMATED",
                            status="API_ERROR",
                            latency_ms=latency_ms,
                            budget_date_cst=today_cst,
                            created_at=get_cst_iso(self._clock),
                        )
                        break

        raise ProviderUnavailableError(f"主备模型均调用失败: {last_error}")

    async def _backoff_sleep(self, attempt: int) -> None:
        base = max(0.0, float(self.settings.finops_retry_backoff_sec))
        if base <= 0:
            return
        delay = min(base * (2**attempt), 2.0)
        await asyncio.sleep(delay)

    def _extract_or_estimate_usage(
        self,
        *,
        data: dict[str, Any],
        est_prompt_tokens: int,
        is_embedding: bool,
    ) -> dict[str, Any]:
        usage = data.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("total_tokens"), int):
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or max(0, int(usage["total_tokens"]) - pt))
            return {"prompt_tokens": pt, "completion_tokens": ct, "usage_source": "API_EXACT"}

        completion_tokens = 0
        if not is_embedding:
            choices = data.get("choices")
            if isinstance(choices, list) and choices:
                first_msg = choices[0].get("message") if isinstance(choices[0], dict) else {}
                reply_text = str(first_msg.get("content", "")) if isinstance(first_msg, dict) else ""
                completion_tokens = self.estimator.count_text(reply_text)
        return {
            "prompt_tokens": est_prompt_tokens,
            "completion_tokens": completion_tokens,
            "usage_source": "ESTIMATED",
        }

    def get_summary(self, days: int = 30) -> dict[str, Any]:
        """返回今日预算水位、近 N 天六大模块开销及状态统计。"""
        budget = ensure_today_budget(self.core_db, self.settings, clock=self._clock)
        today_cst = budget["budget_date_cst"]
        since_date = (
            datetime.strptime(today_cst, "%Y-%m-%d").replace(tzinfo=UTC)
            - _days_delta(days - 1)
        ).strftime("%Y-%m-%d")

        with self.core_db.session() as session:
            mod_rows = session.execute(
                text(
                    """
                    SELECT module_name,
                           COUNT(*) AS call_count,
                           COALESCE(SUM(total_tokens), 0) AS total_tokens,
                           COALESCE(SUM(cost_cny), 0.0) AS cost_cny
                    FROM finops_usage_logs
                    WHERE budget_date_cst >= :since
                      AND status IN ('SUCCESS', 'FAILOVER_SWITCHED')
                    GROUP BY module_name
                    ORDER BY cost_cny DESC, total_tokens DESC
                    """
                ),
                {"since": since_date},
            ).mappings().all()

            status_rows = session.execute(
                text(
                    """
                    SELECT status, COUNT(*) AS cnt
                    FROM finops_usage_logs
                    WHERE budget_date_cst >= :since
                    GROUP BY status
                    """
                ),
                {"since": since_date},
            ).mappings().all()

        return {
            "today_budget": budget,
            "today_modules": get_daily_module_breakdown(self.core_db, today_cst),
            "period_days": days,
            "period_modules": [dict(r) for r in mod_rows],
            "status_counts": {str(r["status"]): int(r["cnt"]) for r in status_rows},
        }

    def _format_provider_row(self, row: Any) -> dict[str, Any]:
        item = dict(row)
        env_var = str(item["api_key_env_var"])
        item["has_api_key"] = bool(resolve_provider_api_key(env_var, self.settings))
        item["is_enabled"] = bool(item["is_enabled"])
        item["is_custom"] = str(item["id"]).startswith("custom_")
        return item

    def list_providers_masked(self) -> list[dict[str, Any]]:
        """返回模型 Provider 列表（严禁返回真实 API Key，仅标示变量名与是否已配）。"""
        with self.core_db.session() as session:
            rows = session.execute(
                text("SELECT * FROM model_providers ORDER BY tier ASC, priority ASC")
            ).mappings().all()
        return [self._format_provider_row(r) for r in rows]

    def create_provider(
        self,
        *,
        provider_code: str,
        display_name: str,
        tier: ModelTier,
        base_url: str,
        model_name: str,
        api_key_env_var: str = "OLLAMA_API_KEY",
        input_price_per_1m_cny: float = 0.0,
        output_price_per_1m_cny: float = 0.0,
        free_quota_note: str = "",
        is_enabled: bool = True,
        priority: int = 50,
    ) -> dict[str, Any]:
        """新增自定义或本地 Ollama 模型 Provider（仅存环境变量名，严禁明文密钥）。"""
        code = str(provider_code or "").strip().lower()
        if not _PROVIDER_CODE_RE.fullmatch(code):
            raise ValueError("provider_code 仅允许小写字母、数字、下划线或连字符（2~48位）")
        if tier not in _VALID_TIERS:
            raise ValueError(f"不支持的模型层级: {tier}")
        clean_name = str(display_name or "").strip()
        if not clean_name:
            raise ValueError("display_name 不能为空")
        clean_model = str(model_name or "").strip()
        if not clean_model or len(clean_model) > 120:
            raise ValueError("model_name 不能为空且不超过 120 字符")
        clean_url = validate_provider_base_url(base_url)
        clean_env = validate_api_key_env_var(api_key_env_var)

        pid = f"custom_{uuid.uuid4().hex[:12]}"
        now_iso = get_cst_iso(self._clock)
        with self.core_db.session() as session:
            dup = session.execute(
                text("SELECT id FROM model_providers WHERE provider_code = :code"),
                {"code": code},
            ).first()
            if dup:
                raise ValueError(f"模型编码 provider_code 已存在: {code}")

            session.execute(
                text(
                    """
                    INSERT INTO model_providers (
                        id, provider_code, display_name, tier, base_url, model_name,
                        api_key_env_var, fallback_provider_id, input_price_per_1m_cny,
                        output_price_per_1m_cny, free_quota_note, is_enabled, priority,
                        created_at, updated_at
                    ) VALUES (
                        :id, :code, :name, :tier, :url, :model,
                        :env_var, NULL, :in_p, :out_p, :note, :enabled, :prio,
                        :ts, :ts
                    )
                    """
                ),
                {
                    "id": pid,
                    "code": code,
                    "name": clean_name[:80],
                    "tier": tier,
                    "url": clean_url,
                    "model": clean_model,
                    "env_var": clean_env,
                    "in_p": max(0.0, float(input_price_per_1m_cny)),
                    "out_p": max(0.0, float(output_price_per_1m_cny)),
                    "note": str(free_quota_note or "")[:300],
                    "enabled": 1 if is_enabled else 0,
                    "prio": max(1, min(999, int(priority))),
                    "ts": now_iso,
                },
            )
            row = session.execute(
                text("SELECT * FROM model_providers WHERE id = :id"), {"id": pid}
            ).mappings().one()
        return self._format_provider_row(row)

    def update_provider(
        self,
        provider_id: str,
        *,
        display_name: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        api_key_env_var: str | None = None,
        input_price_per_1m_cny: float | None = None,
        output_price_per_1m_cny: float | None = None,
        free_quota_note: str | None = None,
        is_enabled: bool | None = None,
        priority: int | None = None,
    ) -> dict[str, Any] | None:
        """更新模型配置、单价、启用状态与优先级（禁止修改真实密钥字段）。"""
        updates: list[str] = ["updated_at = :now_iso"]
        params: dict[str, Any] = {"id": provider_id, "now_iso": get_cst_iso(self._clock)}
        if display_name is not None:
            clean_name = display_name.strip()
            if not clean_name:
                raise ValueError("display_name 不能为空")
            updates.append("display_name = :dname")
            params["dname"] = clean_name[:80]
        if base_url is not None:
            updates.append("base_url = :burl")
            params["burl"] = validate_provider_base_url(base_url)
        if model_name is not None:
            clean_model = model_name.strip()
            if not clean_model or len(clean_model) > 120:
                raise ValueError("model_name 不能为空且不超过 120 字符")
            updates.append("model_name = :mname")
            params["mname"] = clean_model
        if api_key_env_var is not None:
            updates.append("api_key_env_var = :evar")
            params["evar"] = validate_api_key_env_var(api_key_env_var)
        if input_price_per_1m_cny is not None:
            updates.append("input_price_per_1m_cny = :in_p")
            params["in_p"] = float(input_price_per_1m_cny)
        if output_price_per_1m_cny is not None:
            updates.append("output_price_per_1m_cny = :out_p")
            params["out_p"] = float(output_price_per_1m_cny)
        if free_quota_note is not None:
            updates.append("free_quota_note = :note")
            params["note"] = free_quota_note
        if is_enabled is not None:
            updates.append("is_enabled = :enabled")
            params["enabled"] = 1 if is_enabled else 0
        if priority is not None:
            updates.append("priority = :prio")
            params["prio"] = int(priority)

        with self.core_db.session() as session:
            res = session.execute(
                text(f"UPDATE model_providers SET {', '.join(updates)} WHERE id = :id"),
                params,
            )
            if not res.rowcount:
                return None
            row = session.execute(
                text("SELECT * FROM model_providers WHERE id = :id"),
                {"id": provider_id},
            ).mappings().one()
        return self._format_provider_row(row)

    def delete_provider(self, provider_id: str) -> bool:
        """删除用户自定义的模型 Provider（系统预置模板仅允许停用，禁止删除）。"""
        if not str(provider_id or "").startswith("custom_"):
            raise ValueError("系统预置默认模型线路不允许删除，如不使用请点击停用")
        with self.core_db.session() as session:
            res = session.execute(
                text("DELETE FROM model_providers WHERE id = :id"),
                {"id": provider_id},
            )
            return int(res.rowcount or 0) > 0

    async def test_provider(self, provider_id: str) -> dict[str, Any] | None:
        """0-Token 轻量测试模型 Provider /models 接口连通性与本地 Ollama 模型就绪情况。"""
        with self.core_db.session() as session:
            row = session.execute(
                text("SELECT * FROM model_providers WHERE id = :id"),
                {"id": provider_id},
            ).mappings().first()
        if row is None:
            return None

        base_url = str(row["base_url"]).rstrip("/")
        model_name = str(row["model_name"]).strip()
        env_var = str(row["api_key_env_var"]).strip()
        api_key = resolve_provider_api_key(env_var, self.settings)
        if not api_key:
            return {
                "provider_id": provider_id,
                "ok": False,
                "latency_ms": 0,
                "available_models": [],
                "configured_model_found": False,
                "error": f"环境变量 {env_var} 未配置有效密钥",
            }

        t0 = time.monotonic()
        try:
            async with self._client_for_base_url(base_url) as client:
                resp = await client.get(
                    f"{base_url}/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=5.0,
                )
        except httpx.HTTPError as exc:
            latency_ms = int((time.monotonic() - t0) * 1000)
            hint = (
                "；若宿主机运行 Ollama，请确认已设置系统环境变量 OLLAMA_HOST=0.0.0.0:11434 并重启 Ollama"
                if is_local_or_lan_base_url(base_url)
                else ""
            )
            return {
                "provider_id": provider_id,
                "ok": False,
                "latency_ms": latency_ms,
                "available_models": [],
                "configured_model_found": False,
                "error": f"连接 {base_url}/models 失败: {exc}{hint}",
            }

        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code >= 400:
            return {
                "provider_id": provider_id,
                "ok": False,
                "latency_ms": latency_ms,
                "available_models": [],
                "configured_model_found": False,
                "error": f"远端接口返回 HTTP {resp.status_code}",
            }

        available: list[str] = []
        try:
            payload = resp.json()
            raw_list = payload.get("data") or payload.get("models") or []
            if isinstance(raw_list, list):
                for item in raw_list:
                    if isinstance(item, dict):
                        mid = str(item.get("id") or item.get("name") or "").strip()
                        if mid:
                            available.append(mid)
        except ValueError:
            pass

        found = True
        if available:
            found = any(
                m == model_name or (":" not in model_name and m == f"{model_name}:latest")
                for m in available
            )

        return {
            "provider_id": provider_id,
            "ok": True,
            "latency_ms": latency_ms,
            "available_models": available[:25],
            "configured_model_found": found,
            "error": (
                ""
                if found
                else f"服务已连通，但未在 /models 列表找到 `{model_name}`（若用 Ollama 请先执行 `ollama pull {model_name}`）"
            ),
        }

    def list_usage_logs(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        module_name: str | None = None,
        status_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        conditions = ["1=1"]
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if module_name:
            conditions.append("module_name = :mod")
            params["mod"] = module_name
        if status_filter:
            conditions.append("status = :st")
            params["st"] = status_filter

        with self.core_db.session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT id, module_name, provider_id, model_name,
                           prompt_tokens, completion_tokens, total_tokens,
                           cost_cny, usage_source, status, latency_ms,
                           budget_date_cst, created_at
                    FROM finops_usage_logs
                    WHERE {' AND '.join(conditions)}
                    ORDER BY created_at DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                params,
            ).mappings().all()
        return [dict(r) for r in rows]


def _days_delta(days: int) -> Any:
    from datetime import timedelta

    return timedelta(days=max(0, days))


def ensure_finops_json_safe(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)
