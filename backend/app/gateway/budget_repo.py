"""0-Token 每日预算仓储与明细账单格式化（严禁 import LLM，供指令解锁与 FinOps 网关共用）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from app.config import Settings
from app.db.core import CoreDatabaseManager

_CST = timedelta(hours=8)


def get_cst_now(clock: Callable[[], datetime] | None = None) -> datetime:
    """获取当前北京时间（UTC+8），支持测试注入时钟验证跨零点归零。"""
    base = clock() if clock is not None else datetime.now(UTC)
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return base.astimezone(UTC) + _CST


def get_cst_date_str(clock: Callable[[], datetime] | None = None) -> str:
    return get_cst_now(clock).strftime("%Y-%m-%d")


def get_cst_iso(clock: Callable[[], datetime] | None = None) -> str:
    return get_cst_now(clock).isoformat(timespec="milliseconds")


def ensure_today_budget(
    core_db: CoreDatabaseManager,
    settings: Settings,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """确保当前北京时间日期行存在；跨入 00:00 后自动生成新行，昨日临时追加天然失效。"""
    today = get_cst_date_str(clock)
    now_iso = get_cst_iso(clock)
    with core_db.session() as session:
        session.execute(
            text(
                """
                INSERT OR IGNORE INTO finops_daily_budget (
                    budget_date_cst, default_amount_limit_cny, default_token_limit,
                    temp_extra_amount_cny, temp_extra_token_limit, per_call_token_cap,
                    spent_amount_cny, spent_tokens, is_tripped, updated_at
                ) VALUES (
                    :today, :amt, :toks, 0.0, 0, :cap, 0.0, 0, 0, :now_iso
                )
                """
            ),
            {
                "today": today,
                "amt": float(settings.finops_default_amount_limit_cny),
                "toks": int(settings.finops_default_token_limit),
                "cap": int(settings.finops_per_call_token_cap),
                "now_iso": now_iso,
            },
        )
        row = session.execute(
            text("SELECT * FROM finops_daily_budget WHERE budget_date_cst = :today"),
            {"today": today},
        ).mappings().one()
    return enrich_budget_metrics(dict(row))


def enrich_budget_metrics(row: dict[str, Any]) -> dict[str, Any]:
    """计算今日有效总上限与剩余可用额度。"""
    total_amount_limit = float(row["default_amount_limit_cny"]) + float(row["temp_extra_amount_cny"])
    total_token_limit = int(row["default_token_limit"]) + int(row["temp_extra_token_limit"])
    spent_amt = float(row["spent_amount_cny"])
    spent_toks = int(row["spent_tokens"])
    return {
        **row,
        "is_tripped": bool(row["is_tripped"]),
        "total_amount_limit_cny": round(total_amount_limit, 6),
        "total_token_limit": total_token_limit,
        "remaining_amount_cny": round(max(0.0, total_amount_limit - spent_amt), 6),
        "remaining_tokens": max(0, total_token_limit - spent_toks),
    }


def top_up_daily_budget(
    core_db: CoreDatabaseManager,
    settings: Settings,
    extra_cny: float = 0.0,
    extra_tokens: int = 0,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """0-Token 原子追加今日临时额度（仅当日有效）；若新上限高于已用额度则自动解除熔断。"""
    if extra_cny < 0 or extra_tokens < 0:
        raise ValueError("追加额度不能为负数")
    ensure_today_budget(core_db, settings, clock=clock)
    today = get_cst_date_str(clock)
    now_iso = get_cst_iso(clock)

    with core_db.session() as session:
        session.execute(
            text(
                """
                UPDATE finops_daily_budget
                SET temp_extra_amount_cny = temp_extra_amount_cny + :extra_cny,
                    temp_extra_token_limit = temp_extra_token_limit + :extra_toks,
                    updated_at = :now_iso
                WHERE budget_date_cst = :today
                """
            ),
            {
                "extra_cny": float(extra_cny),
                "extra_toks": int(extra_tokens),
                "now_iso": now_iso,
                "today": today,
            },
        )
        row = session.execute(
            text("SELECT * FROM finops_daily_budget WHERE budget_date_cst = :today"),
            {"today": today},
        ).mappings().one()

        total_amt = float(row["default_amount_limit_cny"]) + float(row["temp_extra_amount_cny"])
        total_toks = int(row["default_token_limit"]) + int(row["temp_extra_token_limit"])
        still_over = (float(row["spent_amount_cny"]) >= total_amt) or (
            int(row["spent_tokens"]) >= total_toks
        )
        if row["is_tripped"] and not still_over:
            session.execute(
                text(
                    """
                    UPDATE finops_daily_budget
                    SET is_tripped = 0, tripped_reason = NULL, tripped_at = NULL, updated_at = :now_iso
                    WHERE budget_date_cst = :today
                    """
                ),
                {"now_iso": now_iso, "today": today},
            )
            row = session.execute(
                text("SELECT * FROM finops_daily_budget WHERE budget_date_cst = :today"),
                {"today": today},
            ).mappings().one()

    return enrich_budget_metrics(dict(row))


def update_daily_budget_defaults(
    core_db: CoreDatabaseManager,
    settings: Settings,
    default_amount_limit_cny: float,
    default_token_limit: int,
    per_call_token_cap: int,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """更新今日及后续默认常规日限并重新评估熔断态。"""
    if default_amount_limit_cny <= 0 or default_token_limit <= 0 or per_call_token_cap <= 0:
        raise ValueError("默认预算上限必须大于 0")
    ensure_today_budget(core_db, settings, clock=clock)
    today = get_cst_date_str(clock)
    now_iso = get_cst_iso(clock)

    with core_db.session() as session:
        session.execute(
            text(
                """
                UPDATE finops_daily_budget
                SET default_amount_limit_cny = :amt,
                    default_token_limit = :toks,
                    per_call_token_cap = :cap,
                    updated_at = :now_iso
                WHERE budget_date_cst = :today
                """
            ),
            {
                "amt": float(default_amount_limit_cny),
                "toks": int(default_token_limit),
                "cap": int(per_call_token_cap),
                "now_iso": now_iso,
                "today": today,
            },
        )
        row = session.execute(
            text("SELECT * FROM finops_daily_budget WHERE budget_date_cst = :today"),
            {"today": today},
        ).mappings().one()
    return enrich_budget_metrics(dict(row))


def get_daily_module_breakdown(
    core_db: CoreDatabaseManager,
    budget_date_cst: str,
) -> list[dict[str, Any]]:
    """查询指定日期六大模块开销拆解（0-Token 纯 SQL 统计）。"""
    with core_db.session() as session:
        rows = session.execute(
            text(
                """
                SELECT module_name,
                       COUNT(*) AS call_count,
                       COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost_cny), 0.0) AS cost_cny
                FROM finops_usage_logs
                WHERE budget_date_cst = :d
                  AND status IN ('SUCCESS', 'FAILOVER_SWITCHED')
                GROUP BY module_name
                ORDER BY cost_cny DESC, total_tokens DESC
                """
            ),
            {"d": budget_date_cst},
        ).mappings().all()
    return [dict(r) for r in rows]


def format_private_budget_receipt(
    budget: dict[str, Any],
    breakdown: list[dict[str, Any]] | None = None,
    action_note: str = "今日预算状态",
) -> str:
    """生成仅供主人私聊与后台查阅的详细人民币与 Token 账单（严禁发往群聊）。"""
    state_label = "已触发熔断" if budget["is_tripped"] else "正常运行中"
    lines = [
        f"【大肥鱼 FinOps 隐私账单 · {action_note}】",
        f"- 日期(UTC+8)：{budget['budget_date_cst']} | 状态：{state_label}",
        (
            f"- 今日金额：已用 ¥{budget['spent_amount_cny']:.4f} / 总限 ¥{budget['total_amount_limit_cny']:.2f}"
            f"（常规 ¥{budget['default_amount_limit_cny']:.2f} + 今日临时追加 ¥{budget['temp_extra_amount_cny']:.2f}）"
        ),
        (
            f"- 今日 Token：已用 {budget['spent_tokens']:,} / 总限 {budget['total_token_limit']:,}"
            f"（剩余 {budget['remaining_tokens']:,}，单次上限 {budget['per_call_token_cap']:,}）"
        ),
    ]
    if breakdown:
        lines.append("- 今日各模块消耗：")
        for item in breakdown:
            lines.append(
                f"  · {item['module_name']}: {item['call_count']}次 | "
                f"{int(item['total_tokens']):,} Tokens | ¥{float(item['cost_cny']):.4f}"
            )
    return "\n".join(lines)
