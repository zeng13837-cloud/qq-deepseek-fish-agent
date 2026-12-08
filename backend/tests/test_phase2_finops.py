"""Phase 2 自动化验收测试：FinOps 路由、Failover、三道保险丝、UTC+8 归零与防死锁解锁。"""

from __future__ import annotations

import ast
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.gateway.command_parser import CommandParser
from app.gateway.finops_breaker import BudgetTrippedError, ProviderUnavailableError
from app.gateway.sanitizer import sanitize_group_response
from app.main import create_app


def _make_phase2_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase2Password!2026",
        "jwt_secret_key": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase2-ws-token",
        "siliconflow_api_key": "sk-sf-secret-111122223333",
        "zhipu_api_key": "zp-secret-444455556666",
        "deepseek_api_key": "sk-ds-secret-777788889999",
        "backup_llm_api_key": "sk-bk-secret-000011112222",
        "finops_default_amount_limit_cny": 1.00,
        "finops_default_token_limit": 1000,
        "finops_per_call_token_cap": 300,
        "finops_max_failover_hops": 2,
        "finops_max_retries_per_provider": 1,
        "finops_retry_backoff_sec": 0.0,
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase2Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_three_fuses_recording_alive_and_utc8_midnight_reset(tmp_path: Path) -> None:
    """验证单次上限/日额度熔断、熔断期录制照常运行、Web 追加解锁及 UTC+8 零点自动清零。"""
    # 模拟北京时间 2026-11-26 23:55:00 (= UTC 15:55:00)
    current_utc = [datetime(2026, 11, 26, 15, 55, 0, tzinfo=UTC)]

    def mock_llm(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "测试回复内容"}}],
                "usage": {"prompt_tokens": 600, "completion_tokens": 500, "total_tokens": 1100},
            },
        )

    settings = _make_phase2_settings(tmp_path)
    app = create_app(
        settings,
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(mock_llm)),
        utc_clock=lambda: current_utc[0],
    )

    with TestClient(app) as client:
        finops = app.state.finops
        ingest = app.state.ingest
        headers = _login_headers(client)

        # 1. 第一道保险丝：单次调用超 per_call_token_cap (300) 直接拒绝
        huge_prompt = "你好世界" * 300
        with pytest.raises(BudgetTrippedError, match="PER_CALL_TOKEN_CAP"):
            await finops.call_chat(
                tier="ECONOMY_FREE",
                module_name="SCREENING",
                messages=[{"role": "user", "content": huge_prompt}],
            )

        # 2. 第二/三道保险丝：调用返回 1100 tokens (> 日上限 1000)，立刻触发熔断
        res = await finops.call_chat(
            tier="ECONOMY_FREE",
            module_name="SCREENING",
            messages=[{"role": "user", "content": "初筛一条短消息"}],
        )
        assert res["billing"]["usage_source"] == "API_EXACT"

        with pytest.raises(BudgetTrippedError, match="DAILY_TOKEN_LIMIT"):
            await finops.call_chat(
                tier="ECONOMY_FREE",
                module_name="QA_CREATION",
                messages=[{"role": "user", "content": "熔断后尝试再次调用"}],
            )

        # 3. 熔断期间：Phase 1 0-Token 群录制依然 100% 正常工作！
        ingest_res = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 8801,
                "group_id": 300030003,
                "user_id": 555666,
                "time": 1764172550,
                "sender": {"nickname": "群友A"},
                "message": [{"type": "text", "data": {"text": "熔断期间我发了一句灵感"}}],
            }
        )
        assert ingest_res["accepted"] is True

        # 4. 渠道 3：Web 后台追加 500 Tokens + 2.00 元，立即解除熔断
        top_up_resp = client.post(
            "/api/v1/finops/budget/top-up",
            headers=headers,
            json={"extra_amount_cny": 2.0, "extra_tokens": 500},
        )
        assert top_up_resp.status_code == 200
        assert top_up_resp.json()["is_tripped"] is False
        assert top_up_resp.json()["temp_extra_amount_cny"] == 2.0

        # 5. 时钟跨入次日北京时间 00:01:00 (= UTC 16:01:00) -> 昨日临时追加失效，恢复常规日限
        current_utc[0] = datetime(2026, 11, 26, 16, 1, 0, tzinfo=UTC)
        summary_next_day = client.get("/api/v1/finops/summary", headers=headers).json()
        next_budget = summary_next_day["today_budget"]
        assert next_budget["budget_date_cst"] == "2026-11-27"
        assert next_budget["temp_extra_amount_cny"] == 0.0
        assert next_budget["temp_extra_token_limit"] == 0
        assert next_budget["spent_tokens"] == 0
        assert next_budget["is_tripped"] is False


async def test_failover_429_5xx_estimated_usage_and_loop_guard(tmp_path: Path) -> None:
    """验证主模型 429 自动切备、无 usage 字段自动估算、6 模块记账及全故障 Loop Guard。"""
    call_hosts: list[str] = []

    def mock_failover_transport(request: httpx.Request) -> httpx.Response:
        call_hosts.append(request.url.host)
        if "siliconflow.cn" in request.url.host:
            return httpx.Response(429, json={"error": "rate limit"})
        if "bigmodel.cn" in request.url.host:
            # 备用成功但刻意省略 usage 字段 -> 验证本地估算兜底与 ESTIMATED 标记
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "备用智谱返回的一段创意总结"}}]},
            )
        return httpx.Response(500)

    settings = _make_phase2_settings(tmp_path)
    app = create_app(
        settings,
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(mock_failover_transport)
        ),
    )

    with TestClient(app):
        finops = app.state.finops
        res = await finops.call_chat(
            tier="ECONOMY_FREE",
            module_name="MULTIMODAL_PARSE",
            messages=[{"role": "user", "content": "请解析这段短文本"}],
        )
        assert res["billing"]["status"] == "FAILOVER_SWITCHED"
        assert res["billing"]["usage_source"] == "ESTIMATED"
        assert res["billing"]["completion_tokens"] > 0
        assert call_hosts == ["api.siliconflow.cn", "open.bigmodel.cn"]

        # 校验日志清晰区分 HTTP_429_LIMIT 与 FAILOVER_SWITCHED
        logs = finops.list_usage_logs()
        statuses = {row["status"] for row in logs}
        assert {"HTTP_429_LIMIT", "FAILOVER_SWITCHED"} <= statuses

    # 全线 500 故障测试 Loop Guard 有限退出
    def mock_all_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "upstream down"})

    app_down = create_app(
        _make_phase2_settings(tmp_path / "down"),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(mock_all_500)
        ),
    )
    with TestClient(app_down):
        with pytest.raises(ProviderUnavailableError):
            await app_down.state.finops.call_chat(
                tier="HIGH_IQ_ON_DEMAND",
                module_name="TECH_ADVISOR",
                messages=[{"role": "user", "content": "架构建议"}],
            )
        down_logs = app_down.state.finops.list_usage_logs(status_filter="API_ERROR")
        assert len(down_logs) == 2


async def test_zero_token_unlock_channels_and_group_privacy_sanitizer(tmp_path: Path) -> None:
    """验证熔断后群/私聊 0-Token 解锁、群内极简隐私回执、私聊详细账单及出口安检哨兵。"""
    settings = _make_phase2_settings(tmp_path)
    app = create_app(settings)

    sent_calls: list[tuple[str, dict]] = []

    with TestClient(app):
        dispatcher = app.state.budget_dispatcher
        onebot = app.state.onebot
        onebot.connected = True

        async def _capture_call_api(action: str, params: dict | None = None, timeout: float = 15.0):
            sent_calls.append((action, params or {}))
            return {"message_id": 1}

        onebot.call_api = _capture_call_api  # type: ignore[method-assign]

        # 先手工触发当日熔断
        with app.state.core_db.session() as session:
            from app.gateway.budget_repo import ensure_today_budget

            today_row = ensure_today_budget(app.state.core_db, settings)
            session.execute(
                text(
                    "UPDATE finops_daily_budget SET is_tripped = 1, spent_amount_cny = 1.00 "
                    "WHERE budget_date_cst = :d"
                ),
                {"d": today_row["budget_date_cst"]},
            )

        # 1. 渠道 1：主人在群内发 /预算 追加 2元 -> 必须解锁成功，群回复不含任何金额，详单发私聊
        grp_res = await dispatcher.dispatch_if_budget_command(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 300030003,
                "user_id": 200020002,
                "message": [{"type": "text", "data": {"text": "/预算 追加 2元"}}],
            }
        )
        assert grp_res is not None
        assert grp_res["budget"]["is_tripped"] is False
        assert grp_res["budget"]["temp_extra_amount_cny"] == 2.0
        assert "元" not in grp_res["group_reply"]
        assert "¥" not in grp_res["group_reply"]
        assert "2.00" not in grp_res["group_reply"]

        group_msgs = [p["message"] for act, p in sent_calls if act == "send_group_msg"]
        priv_msgs = [p["message"] for act, p in sent_calls if act == "send_private_msg"]
        assert len(group_msgs) == 1
        assert group_msgs[0] == "收到，已恢复就绪"
        assert len(priv_msgs) == 1
        assert "¥2.00" in priv_msgs[0]

        # 2. 渠道 2：主人私聊 /预算 追加 1.5元 -> 绝不发往群聊
        sent_calls.clear()
        priv_res = await dispatcher.dispatch_if_budget_command(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200020002,
                "message": [{"type": "text", "data": {"text": "/预算 追加 1.5元"}}],
            }
        )
        assert priv_res is not None
        assert priv_res["budget"]["temp_extra_amount_cny"] == 3.5
        assert not any(act == "send_group_msg" for act, _ in sent_calls)
        assert any(act == "send_private_msg" for act, _ in sent_calls)

    # 3. 出口安检哨兵 group_response_sanitizer 拦截测试
    leak_budget = sanitize_group_response("今日已消费 ¥1.20，余额不足")
    assert leak_budget.was_blocked is True
    assert "BUDGET_OR_CURRENCY_LEAK" in leak_budget.violations

    leak_private = sanitize_group_response("[私密] 这条客户报价不能外传")
    assert leak_private.was_blocked is True
    assert "PRIVATE_MARKER_LEAK" in leak_private.violations

    leak_qq = sanitize_group_response("请联系群友 987654321 查看 [来源：老王 / 2026-11-26]")
    assert leak_qq.was_blocked is False
    assert leak_qq.redacted_qq_count == 1
    assert "987654321" not in leak_qq.safe_text
    assert "2026-11-26" in leak_qq.safe_text


def test_group_dual_trigger_cooldown_whitelist_and_private_prefixes() -> None:
    """验证群双触发/@防刷冷却/白名单拦截，以及私聊 7 大显式前缀防串台路由。"""
    now_mono = [100.0]
    parser = CommandParser(monotonic_clock=lambda: now_mono[0])
    profile_cooldown = {
        "at_trigger_mode": "ALL_COOLDOWN",
        "at_cooldown_sec": 30,
        "whitelist_qq_ids_json": json.dumps(["888000111"]),
    }

    # 1. 普通聊天彻底潜水忽略
    chat_evt = {
        "group_id": 300030003,
        "user_id": 555666,
        "message": [{"type": "text", "data": {"text": "大家觉得这个想法怎么样？"}}],
    }
    assert parser.parse_group_event(chat_evt, profile_cooldown, "100010001", "200020002").action == "SILENT_IGNORE"

    # 2. 非主人发 /预算 与 /群管 被拒
    non_master_cmd = {
        "group_id": 300030003,
        "user_id": 555666,
        "message": [{"type": "at", "data": {"qq": "100010001"}}, {"type": "text", "data": {"text": " /预算 追加 5元"}}],
    }
    assert parser.parse_group_event(non_master_cmd, profile_cooldown, "100010001", "200020002").action == "PERMISSION_DENIED"

    # 3. @大肥鱼 30s 冷却防刷
    at_evt = {
        "group_id": 300030003,
        "user_id": 555666,
        "message": [{"type": "at", "data": {"qq": "100010001"}}, {"type": "text", "data": {"text": " 总结下刚才的讨论"}}],
    }
    assert parser.parse_group_event(at_evt, profile_cooldown, "100010001", "200020002").action == "GROUP_CHAT_QUERY"
    now_mono[0] = 110.0
    assert parser.parse_group_event(at_evt, profile_cooldown, "100010001", "200020002").action == "COOLDOWN_SKIPPED"
    now_mono[0] = 131.0
    assert parser.parse_group_event(at_evt, profile_cooldown, "100010001", "200020002").action == "GROUP_CHAT_QUERY"

    # 4. MASTER_WHITELIST 模式下仅白名单与主人可触发 @
    profile_wl = {**profile_cooldown, "at_trigger_mode": "MASTER_WHITELIST"}
    assert parser.parse_group_event(at_evt, profile_wl, "100010001", "200020002").action == "PERMISSION_DENIED"
    wl_evt = {**at_evt, "user_id": 888000111}
    assert parser.parse_group_event(wl_evt, profile_wl, "100010001", "200020002").action == "GROUP_CHAT_QUERY"

    # 5. 主人无 @ 显式唤醒词 /群管 /预算
    master_wake = {
        "group_id": 300030003,
        "user_id": 200020002,
        "message": [{"type": "text", "data": {"text": "大肥鱼，追加预算 3元"}}],
    }
    parsed_wake = parser.parse_group_event(master_wake, profile_wl, "100010001", "200020002")
    assert parsed_wake.action == "BUDGET_CMD"
    assert parsed_wake.top_up_cny == 3.0

    # 6. 私聊 7 大显式前缀路由
    expected = [
        ("/记灵感 新点子", "FLASH_NOTE"),
        ("/查灵感 商业化", "QUERY_KB"),
        ("/查原始 昨天截图", "SEARCH_RAW"),
        ("/纠偏 上条答错了", "CORRECTION"),
        ("/顾问 上云评估", "TECH_ADVISOR"),
        ("/群管 设精华", "GROUP_ADMIN_CMD"),
        ("/预算 查询", "BUDGET_CMD"),
        ("随便聊聊", "AUTO_INTENT"),
    ]
    for msg, act in expected:
        p = parser.parse_private_message("200020002", msg, "200020002")
        assert p is not None and p.action == act
    assert parser.parse_private_message("999999", "/预算 查询", "200020002") is None


def test_finops_api_providers_edit_and_zero_secret_leak(tmp_path: Path) -> None:
    """验证 FinOps 控制台 API、单价编辑及返回结果严禁包含任何真实 API Key。"""
    settings = _make_phase2_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        headers = _login_headers(client)

        prov_resp = client.get("/api/v1/finops/providers", headers=headers)
        assert prov_resp.status_code == 200
        raw_text = prov_resp.text
        for secret in (
            "sk-sf-secret-111122223333",
            "zp-secret-444455556666",
            "sk-ds-secret-777788889999",
            "sk-bk-secret-000011112222",
        ):
            assert secret not in raw_text

        providers = prov_resp.json()["providers"]
        assert len(providers) == 7
        assert all(p["has_api_key"] is True for p in providers)

        upd = client.put(
            "/api/v1/finops/providers/prov_deepseek_chat",
            headers=headers,
            json={"input_price_per_1m_cny": 1.5, "priority": 5},
        )
        assert upd.status_code == 200
        assert upd.json()["input_price_per_1m_cny"] == 1.5
        assert upd.json()["priority"] == 5

        defs = client.put(
            "/api/v1/finops/budget/defaults",
            headers=headers,
            json={
                "default_amount_limit_cny": 3.0,
                "default_token_limit": 800000,
                "per_call_token_cap": 40000,
            },
        )
        assert defs.status_code == 200
        assert defs.json()["default_amount_limit_cny"] == 3.0


def test_code_law_2_zero_llm_in_command_parser_and_sanitizer() -> None:
    """代码铁律 #2 静态 AST 审计：0-Token 指令网关、预算仓储与出口哨兵禁连任何 LLM/HTTP。"""
    backend_app = Path(__file__).resolve().parents[1] / "app"
    zero_token_files = [
        backend_app / "gateway" / "budget_repo.py",
        backend_app / "gateway" / "sanitizer.py",
        backend_app / "gateway" / "command_parser.py",
    ]
    forbidden = {
        "openai",
        "anthropic",
        "google",
        "litellm",
        "httpx",
        "app.gateway.finops_breaker",
    }

    for file_path in zero_token_files:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden and alias.name.split(".")[0] not in forbidden
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert (
                    node.module not in forbidden
                    and node.module.split(".")[0] not in forbidden
                )


async def test_custom_ollama_provider_crud_proxy_bypass_and_chat_routing(tmp_path: Path) -> None:
    """验证自定义 Ollama 模型增删改、本地地址代理绕过、0-Token /models 测试及优先级路由。"""
    from app.gateway.finops_breaker import is_local_or_lan_base_url

    assert is_local_or_lan_base_url("http://host.docker.internal:11434/v1") is True
    assert is_local_or_lan_base_url("http://127.0.0.1:11434/v1") is True
    assert is_local_or_lan_base_url("https://api.deepseek.com/v1") is False

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": "qwen2.5:7b"}, {"id": "bge-m3:latest"}]},
            )
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content.decode("utf-8"))
            assert body["model"] == "qwen2.5:14b"
            assert request.headers.get("Authorization") == "Bearer ollama"
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "来自本地 Ollama 响应"}}],
                    "usage": {"prompt_tokens": 18, "completion_tokens": 9, "total_tokens": 27},
                },
            )
        return httpx.Response(404)

    settings = _make_phase2_settings(tmp_path)
    assert settings.ollama_api_key == "ollama"
    app = create_app(
        settings,
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 拒绝填入明文密钥前缀到 api_key_env_var
        bad = client.post(
            "/api/v1/finops/providers",
            headers=headers,
            json={
                "provider_code": "bad_ollama",
                "display_name": "Bad Key",
                "tier": "ECONOMY_FREE",
                "base_url": "http://host.docker.internal:11434/v1",
                "model_name": "qwen2.5:7b",
                "api_key_env_var": "sk-raw-secret-forbidden",
            },
        )
        assert bad.status_code == 400

        # 创建自定义 Ollama 线路并测试 /models 连通
        created = client.post(
            "/api/v1/finops/providers",
            headers=headers,
            json={
                "provider_code": "ollama_local_qwen",
                "display_name": "宿主机 Ollama Qwen2.5",
                "tier": "ECONOMY_FREE",
                "base_url": "http://host.docker.internal:11434/v1",
                "model_name": "qwen2.5:7b",
                "api_key_env_var": "OLLAMA_API_KEY",
                "priority": 5,
            },
        )
        assert created.status_code == 201
        cid = created.json()["id"]
        assert cid.startswith("custom_")
        assert created.json()["has_api_key"] is True

        test_ok = client.post(f"/api/v1/finops/providers/{cid}/test", headers=headers)
        assert test_ok.status_code == 200
        assert test_ok.json()["ok"] is True
        assert test_ok.json()["configured_model_found"] is True
        assert "qwen2.5:7b" in test_ok.json()["available_models"]

        # 修改模型名并路由调用验证 priority=5 优先走 Ollama 且 0 费用
        upd = client.put(
            f"/api/v1/finops/providers/{cid}",
            headers=headers,
            json={"model_name": "qwen2.5:14b", "priority": 3},
        )
        assert upd.status_code == 200 and upd.json()["model_name"] == "qwen2.5:14b"

        chat_res = await app.state.finops.call_chat(
            tier="ECONOMY_FREE",
            module_name="SCREENING",
            messages=[{"role": "user", "content": "测试本地模型"}],
        )
        assert chat_res["billing"]["provider_id"] == cid
        assert chat_res["billing"]["cost_cny"] == 0.0
        assert any(u.startswith("http://host.docker.internal:11434/v1/") for u in seen_urls)

        # 预置模板不允许删除，自定义线路可正常删除
        seed_del = client.delete("/api/v1/finops/providers/prov_deepseek_chat", headers=headers)
        assert seed_del.status_code == 400
        cust_del = client.delete(f"/api/v1/finops/providers/{cid}", headers=headers)
        assert cust_del.status_code == 200 and cust_del.json()["deleted"] is True
