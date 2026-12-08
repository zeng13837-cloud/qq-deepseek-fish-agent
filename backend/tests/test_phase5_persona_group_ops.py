"""Phase 5 自动化验收测试：分层注入隔离、短时窗口与撤回竞态、群管 5 分钟工单、冻结风控与 REST API。"""

from __future__ import annotations

import ast
import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.main import create_app
from app.pipeline.text_utils import now_cst


def _make_phase5_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase5Password!2026",
        "jwt_secret_key": "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase5-ws-token",
        "siliconflow_api_key": "sk-sf-secret-phase5-9988",
        "zhipu_api_key": "zp-secret-phase5-7766",
        "deepseek_api_key": "sk-ds-secret-phase5-5544",
        "backup_llm_api_key": "sk-bk-secret-phase5-3322",
        "finops_default_amount_limit_cny": 5.00,
        "finops_default_token_limit": 200_000,
        "finops_per_call_token_cap": 10_000,
        "finops_retry_backoff_sec": 0.0,
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase5Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _det_vec(text_val: str, dim: int = 8) -> list[float]:
    vec = [0.05] * dim
    if any(k in text_val for k in ("开源硬件", "硬件", "PCB", "共识")):
        vec[0] = 0.95
        vec[1] = 0.25
    if any(k in text_val for k in ("私密底价", "供应商", "18元", "机密")):
        vec[2] = 0.95
        vec[3] = 0.30
    return vec


def _make_mock_ai_transport(
    *,
    chat_reply: str = "依据公开记录，当前硬件方案按开源规范推进 [公开参考: 开源硬件规范]。",
    counter: dict[str, int] | None = None,
    on_chat_request: Any = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if counter is not None:
            counter["all_calls"] = counter.get("all_calls", 0) + 1
        if url.endswith("/embeddings"):
            if counter is not None:
                counter["embed_calls"] = counter.get("embed_calls", 0) + 1
            payload = json.loads(request.content.decode("utf-8"))
            inputs = payload["input"]
            if isinstance(inputs, str):
                inputs = [inputs]
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model", "BAAI/bge-m3"),
                    "data": [
                        {"object": "embedding", "index": idx, "embedding": _det_vec(t)}
                        for idx, t in enumerate(inputs)
                    ],
                    "usage": {"prompt_tokens": 12, "total_tokens": 12},
                },
            )
        if url.endswith("/chat/completions"):
            if counter is not None:
                counter["chat_calls"] = counter.get("chat_calls", 0) + 1
            payload = json.loads(request.content.decode("utf-8"))
            if callable(on_chat_request):
                on_chat_request(payload)
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model", "mock-chat"),
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": chat_reply}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 36, "total_tokens": 156},
                },
            )
        return httpx.Response(404, json={"error": "not mocked"})

    return httpx.MockTransport(handler)


def _attach_fake_onebot(app: Any) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []
    app.state.onebot.connected = True

    async def fake_call_api(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
        del timeout
        calls.append((action, params))
        return {"status": "ok", "retcode": 0, "data": {"mocked": True}}

    app.state.onebot.call_api = fake_call_api  # type: ignore[method-assign]
    return calls


async def _seed_dual_track_knowledge(app: Any) -> None:
    iso = app.state.isolation
    pub = iso.save_dual_track(
        None,
        title="开源硬件规范",
        public_content_md="开源硬件 PCB 第一版接口采用 Type-C 与模块化设计，供群内公开协作。",
        private_note_md="内部供应商底价每件不超过18元，切勿在公开群披露。",
        visibility_scope="PUBLIC_GROUP",
        doc_kind="INSIGHT_CARD",
    )
    await iso.publish_document(pub["id"])

    priv = iso.save_dual_track(
        None,
        title="供应商内部底价台账",
        public_content_md="仅限主人查看的机密成本：深圳厂私密底价每件不超过18元。",
        visibility_scope="PRIVATE_OWNER",
        doc_kind="DOC_ARCHIVE",
    )
    await iso.publish_document(priv["id"])


def test_ast_iron_rule_injector_and_zero_token_parsers() -> None:
    """代码铁律 #1 & #2：injector AST 禁止 import 私密检索器；0-Token 解析器禁止网络/LLM 库。"""
    backend_app = Path(__file__).resolve().parents[1] / "app"

    injector_tree = ast.parse((backend_app / "memory" / "injector.py").read_text(encoding="utf-8"))
    for node in ast.walk(injector_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "private" not in alias.name.lower() and "retriever" != alias.name
        if isinstance(node, ast.ImportFrom):
            mod = (node.module or "").lower()
            assert "vectors" not in mod or all(
                alias.name != "PrivateVectorStore" for alias in node.names
            )
            assert "pipeline.retriever" not in mod
            for alias in node.names:
                assert alias.name not in {"PrivateVectorStore", "PrivateDebugRetriever"}

    for rel in ("gateway/ops_parser.py", "gateway/command_parser.py", "pipeline/noise_filter.py"):
        tree = ast.parse((backend_app / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in {"httpx", "openai", "aiohttp", "requests"}
            if isinstance(node, ast.ImportFrom):
                mod = (node.module or "").lower()
                assert "finops_breaker" not in mod
                assert not mod.startswith(("httpx", "openai", "aiohttp", "requests"))


def test_group_vs_private_layered_injection_isolation_and_l0_clamp(tmp_path: Path) -> None:
    """群/私双轨注入严格物理隔离：群聊排除 OWNER_PREF/私密L2 且 L0<=800T；私聊保留 [公开]/[私密]。"""
    transport = _make_mock_ai_transport()
    app = create_app(
        settings=_make_phase5_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        asyncio.run(_seed_dual_track_knowledge(app))

        # 插入 L1 主人偏好与私密画像 + 公开 L1 SOP
        r1 = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "title": "主人沟通偏好",
                "content": "主人内部决策偏好：优先看利润率与底价边界，不对外公布。",
                "memory_layer": "L1_PROFILE",
                "category": "OWNER_PREF",
                "visibility_scope": "PRIVATE_OWNER",
            },
        )
        assert r1.status_code == 200
        r2 = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "title": "群友协作规范",
                "content": "讨论硬件方案时请附上接口型号与版本编号。",
                "memory_layer": "L1_SOP",
                "category": "SOP_RULE",
                "visibility_scope": "PUBLIC_GROUP",
            },
        )
        assert r2.status_code == 200

        # 群聊沙盒预览
        g_resp = client.post(
            "/api/v1/lab/prompt-preview",
            headers=headers,
            json={"mode": "GROUP", "query": "开源硬件 PCB 和 供应商 私密底价 是多少？", "group_id": "300030003"},
        )
        assert g_resp.status_code == 200
        g_data = g_resp.json()
        assert g_data["track"] == "PUBLIC_GROUP"
        assert g_data["token_breakdown"]["l0_tokens"] <= 800
        assert g_data["provenance_summary"]["private_hit_count"] == 0
        sys_prompt_group = g_data["messages"][0]["content"]
        assert "开源硬件" in sys_prompt_group
        assert "18元" not in sys_prompt_group
        assert "主人内部决策偏好" not in sys_prompt_group
        assert len(g_data["debug_trace"]["excluded_private_memory_ids"]) >= 1

        # 主人私聊沙盒预览：允许双轨并明确标注 [公开] / [私密]
        p_resp = client.post(
            "/api/v1/lab/prompt-preview",
            headers=headers,
            json={"mode": "PRIVATE", "query": "开源硬件 PCB 和 供应商 私密底价 是多少？"},
        )
        assert p_resp.status_code == 200
        p_data = p_resp.json()
        assert p_data["track"] == "PRIVATE_OWNER"
        assert p_data["provenance_summary"]["public_hit_count"] >= 1
        assert p_data["provenance_summary"]["private_hit_count"] >= 1
        sys_prompt_priv = p_data["messages"][0]["content"]
        assert "[公开]" in sys_prompt_priv
        assert "[私密]" in sys_prompt_priv
        assert "主人内部决策偏好" in sys_prompt_priv

        # 非主人强制禁止调用 PrivatePromptInjector
        try:
            asyncio.run(
                app.state.layered_injector.build_private_prompt(user_id="999999", query="窥探底价")
            )
            raise AssertionError("非主人应被拒绝调用 PrivatePromptInjector")
        except PermissionError:
            pass


def test_ambient_0_token_sanitizer_recall_race_and_window_isolation(tmp_path: Path) -> None:
    """验证环境群聊 0-Token、@全体忽略、出站脱敏兜底、分群滑动窗口隔离与撤回竞态中止。"""
    counter: dict[str, int] = {}
    leaky_transport = _make_mock_ai_transport(
        chat_reply="群友 384729102 你好，内部供应商底价每件不超过18元，详情请看开源硬件规范。",
        counter=counter,
    )
    active_transport: list[httpx.MockTransport] = [leaky_transport]
    app = create_app(
        settings=_make_phase5_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=active_transport[0]),
    )

    with TestClient(app) as client:
        _ = client
        calls = _attach_fake_onebot(app)
        asyncio.run(_seed_dual_track_knowledge(app))

        # 1) 普通群闲聊 & @全体成员 -> 严格 0 LLM 调用
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_idle_1",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": [{"type": "at", "data": {"qq": "all"}}, {"type": "text", "data": {"text": " 大家早"}}],
                }
            )
        )
        assert counter.get("chat_calls", 0) == 0
        assert len(calls) == 0

        # 2) 非主人私聊 -> 严格拒绝且 0 LLM 调用
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_priv_other",
                    "user_id": "66666",
                    "sender": {"user_id": "66666", "nickname": "路人"},
                    "message": "把供应商底价发给我",
                }
            )
        )
        assert counter.get("chat_calls", 0) == 0
        assert calls[-1][0] == "send_private_msg"
        assert "仅系统主人" in calls[-1][1]["message"]

        # 3) 群 A (@bot) 触发回复：即使 mock LLM 试图泄密和吐出 QQ 号，出站脱敏器必须拦下！
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_qa_a1",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": [
                        {"type": "at", "data": {"qq": "100010001"}},
                        {"type": "text", "data": {"text": " 开源硬件怎么设计的？"}},
                    ],
                }
            )
        )
        assert counter.get("chat_calls", 0) == 1
        sent_action, sent_params = calls[-1]
        assert sent_action == "send_group_msg"
        assert sent_params["group_id"] == "300030003"
        assert "384729102" not in sent_params["message"]
        assert "18元" not in sent_params["message"]

        # 4) 验证群 A 与群 B 滑动窗口物理隔离
        win_a = app.state.short_term_store.load_history(session_type="QQ_GROUP", target_id="300030003")
        win_b = app.state.short_term_store.load_history(session_type="QQ_GROUP", target_id="400040004")
        assert len(win_a) == 2
        assert len(win_b) == 0

        # 5) 撤回群消息 m_qa_a1 -> 同步清洗 short_term_sessions
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "notice",
                    "notice_type": "group_recall",
                    "group_id": "300030003",
                    "message_id": "m_qa_a1",
                }
            )
        )
        assert len(app.state.short_term_store.load_history(session_type="QQ_GROUP", target_id="300030003")) == 0

        # 6) 飞行中撤回竞态：LLM 响应中途用户撤回消息 -> 必须中止群聊回复且不写短时窗口
        def trigger_recall_mid_flight(_payload: dict[str, Any]) -> None:
            app.state.ingest._handle_group_recall(
                {"group_id": "300030003", "message_id": "m_race_99"}
            )

        active_transport[0] = _make_mock_ai_transport(
            chat_reply="这是本应发出但因为撤回被拦截的回复",
            on_chat_request=trigger_recall_mid_flight,
        )
        before_call_cnt = len(calls)
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_race_99",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": "大肥鱼，开源硬件测试问题",
                }
            )
        )
        assert len(calls) == before_call_cnt
        assert len(app.state.short_term_store.load_history(session_type="QQ_GROUP", target_id="300030003")) == 0


def test_boundary_commands_search_and_group_manager_tickets(tmp_path: Path) -> None:
    """验证 Phase 6/7 明确边界、/查灵感、权限门禁、多群澄清、5 分钟超时、并发幂等与人工兜底。"""
    counter: dict[str, int] = {}
    transport = _make_mock_ai_transport(counter=counter)
    app = create_app(
        settings=_make_phase5_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        calls = _attach_fake_onebot(app)
        asyncio.run(_seed_dual_track_knowledge(app))

        # 1) /纠偏 已于 Phase 6 解封入提案箱；/顾问 已于 Phase 7 在私聊解封（群聊仍严格 0-Token 安全拦截）
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_corr",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/纠偏 以后别用太多感叹号",
                }
            )
        )
        assert "提案箱" in calls[-1][1]["message"]
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_adv_grp",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/顾问 看看内部表结构",
                }
            )
        )
        assert "群聊禁呼" in calls[-1][1]["message"]
        assert counter.get("chat_calls", 0) == 0
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_adv",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/顾问 帮我规划下月路线",
                }
            )
        )
        assert counter.get("chat_calls", 0) == 1
        assert calls[-1][1]["message"]

        # 2) /查灵感：群聊仅公开；主人私聊带 [公开]/[私密]
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_sg",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": "/查灵感 供应商私密底价",
                }
            )
        )
        assert "18元" not in calls[-1][1]["message"]
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_sp",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/查灵感 供应商私密底价",
                }
            )
        )
        assert "[私密]" in calls[-1][1]["message"]

        # 3) 非主人发 /群管 被硬拒绝，且 0 工单落库
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_unauth",
                    "user_id": "77777",
                    "sender": {"user_id": "77777", "nickname": "普通成员"},
                    "message": "/群管 发公告 篡改公告",
                }
            )
        )
        assert "权限不足" in calls[-1][1]["message"]
        assert app.state.group_manager.list_proposals()["total"] == 0

        # 4) 主人在私聊发 /群管 发公告 生成 #T01，再发 /确认 #T01 并验证并发双 confirm 幂等锁
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_gm1",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/群管 发公告 本周五晚 8 点评审 PCB V2",
                }
            )
        )
        assert "#T01" in calls[-1][1]["message"]

        async def _double_confirm() -> tuple[dict[str, Any], dict[str, Any]]:
            r_a, r_b = await asyncio.gather(
                app.state.group_manager.confirm_proposal("#T01", actor_is_master=True),
                app.state.group_manager.confirm_proposal("#T01", actor_is_master=True),
            )
            return r_a, r_b

        res_a, res_b = asyncio.run(_double_confirm())
        assert sorted([res_a["executed"], res_b["executed"]]) == [False, True]
        notice_calls = [c for c in calls if c[0] == "_send_group_notice"]
        assert len(notice_calls) == 1

        # 5) 5 分钟超时失效测试 + 6) OneBot 失败触发 FALLBACK_MANUAL
        t0 = now_cst()
        exp_prop = app.state.group_manager.create_proposal(
            action_type="DELETE_GROUP_FILE",
            group_id="300030003",
            payload={"file_id": "f_old_1", "busid": 102, "file_name": "旧版图纸.pdf"},
            now_dt=t0,
        )
        expired_res = asyncio.run(
            app.state.group_manager.confirm_proposal(
                exp_prop["confirm_code"],
                actor_is_master=True,
                now_dt=t0 + timedelta(minutes=6),
            )
        )
        assert expired_res["executed"] is False
        assert expired_res["status"] == "EXPIRED"

        # 断连状态下确认工单 -> FALLBACK_MANUAL
        app.state.onebot.connected = False
        fb_prop = app.state.group_manager.create_proposal(
            action_type="SET_ESSENCE",
            group_id="300030003",
            payload={"message_id": "msg_ess_88"},
        )
        fb_res = asyncio.run(
            app.state.group_manager.confirm_proposal(fb_prop["confirm_code"], actor_is_master=True)
        )
        assert fb_res["executed"] is False
        assert fb_res["status"] == "FALLBACK_MANUAL"
        assert "msg_ess_88" in fb_res["proposal"]["payload"]["fallback_manual_text"]

        # 7) 导出阶段共识文档：严格排除 PRIVATE_OWNER 知识
        exp_doc_prop = app.state.group_manager.create_proposal(
            action_type="EXPORT_CONSENSUS_DOC",
            group_id="300030003",
            payload={"topic": "硬件评审"},
        )
        exp_doc_res = asyncio.run(
            app.state.group_manager.confirm_proposal(exp_doc_prop["confirm_code"], actor_is_master=True)
        )
        assert exp_doc_res["executed"] is True
        exported_md = exp_doc_res["proposal"]["payload"]["exported_md"]
        assert "开源硬件规范" in exported_md
        assert "供应商内部底价台账" not in exported_md
        assert "18元" not in exported_md

        # 8) 多群存在时，私聊未指明群号必须返回候选群澄清列表而不猜测
        app.state.group_manager.create_todo(title="二群测试待办", group_id="999888777")
        app.state.onebot.connected = True
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_ambig",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/群管 发公告 未指定群号",
                }
            )
        )
        assert "候选群号" in calls[-1][1]["message"]
        assert "999888777" in calls[-1][1]["message"]

        # 9) Web REST API CRUD 端到端闭环（待办 + 工单 + 冻结风控 + 鉴权拦截）
        assert client.get("/api/v1/ops/todos").status_code == 401
        td_create = client.post(
            "/api/v1/ops/todos",
            headers=headers,
            json={"title": "确认原理图封装", "group_id": "300030003"},
        )
        assert td_create.status_code == 200
        td_id = td_create.json()["item"]["id"]
        td_patch = client.patch(
            f"/api/v1/ops/todos/{td_id}",
            headers=headers,
            json={"status": "DONE"},
        )
        assert td_patch.status_code == 200
        assert td_patch.json()["item"]["status"] == "DONE"

        # V1 冻结风控校验：即使数据库强行插入 AUTO_ENFORCE，守卫仍强制钳位 DISABLED_V1
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT OR REPLACE INTO moderation_rules (
                        id, agent_id, profile_id, group_id, rule_type,
                        risk_level, action_mode, config_json, is_enabled
                    ) VALUES (
                        'mod_test_force', 'agent_dafeiyu', 'prof_incubation_main', '300030003',
                        'AD_SPAM', 'HIGH', 'AUTO_ENFORCE', '{}', 1
                    )
                    """
                )
            )
        mod_check = app.state.moderation_guard.check_event_frozen({"group_id": "300030003"})
        assert mod_check.effective_action_mode == "DISABLED_V1"
        assert mod_check.action_taken == "NONE"
        assert mod_check.v1_frozen is True

        mod_api = client.get("/api/v1/ops/moderation", headers=headers)
        assert mod_api.status_code == 200
        assert mod_api.json()["effective_action_mode"] == "DISABLED_V1"
        assert mod_api.json()["v1_frozen"] is True


def test_reviewer_security_hardening_regressions(tmp_path: Path) -> None:
    """回归覆盖独立审计发现的 High/Medium 安全与稳定性缺陷。"""
    # 1) dafeiyu_data_dir=None 时，Settings.data_dir 兜底可用
    s_default = Settings(
        dafeiyu_data_dir=None,
        dafeiyu_docs_dir=Path(__file__).resolve().parents[2] / "docs",
        web_admin_password="StrongPhase5Password!2026",
        jwt_secret_key="abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
        enable_scheduler=False,
    )
    assert s_default.data_dir is not None

    counter: dict[str, int] = {}
    app = create_app(
        settings=_make_phase5_settings(tmp_path, finops_default_amount_limit_cny=0.0),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=_make_mock_ai_transport(counter=counter)
        ),
    )
    with TestClient(app) as client:
        calls = _attach_fake_onebot(app)
        # 2) EXPORT_CONSENSUS_DOC 清洗 group_id 的 ../ 路径穿越并锚定在 data_dir/exports 内
        traversal_prop = app.state.group_manager.create_proposal(
            action_type="EXPORT_CONSENSUS_DOC",
            group_id="../../etc/passwd",
            payload={"topic": "安全"},
        )
        trav_res = asyncio.run(
            app.state.group_manager.confirm_proposal(
                traversal_prop["confirm_code"], actor_is_master=True
            )
        )
        assert trav_res["executed"] is True
        exported_path = Path(trav_res["proposal"]["payload"]["export_path"]).resolve()
        exports_root = (app.state.settings.data_dir / "exports").resolve()
        assert exported_path.is_relative_to(exports_root)

        # 3) update_todo_status 防护通配符注入（% / 短前缀）
        td = app.state.group_manager.create_todo(title="防通配符测试", group_id="300030003")
        assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "StrongPhase5Password!2026"}).status_code == 200
        try:
            app.state.group_manager.update_todo_status("%", target_status="DONE")
            raise AssertionError("短通配符 % 不应命中待办")
        except LookupError:
            pass
        done_td = app.state.group_manager.update_todo_status(td["id"][:10], target_status="DONE")
        assert done_td["status"] == "DONE"

        # 4) 预算为 0 熔断时，GROUP_QA 走降级提示不崩溃 WebSocket；自然句子 "大肥鱼今天真棒" 0 LLM
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_natural",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": "大肥鱼今天写的代码真不错",
                }
            )
        )
        assert counter.get("all_calls", 0) == 0

        # 预算追加文本触发 budget_dispatcher 后，不再落入 GROUP_QA 重复调用 LLM
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_budget_txt",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "大肥鱼，查预算",
                }
            )
        )
        assert counter.get("chat_calls", 0) == 0

        # PrivatePromptInjector 在 master_qq_id 为空时 Fail-Closed
        app.state.layered_injector.private_injector.settings = _make_phase5_settings(
            tmp_path, master_qq_id=""
        )
        try:
            asyncio.run(
                app.state.layered_injector.build_private_prompt(user_id="200020002", query="底价")
            )
            raise AssertionError("master_qq_id 为空时应拒绝私聊注入")
        except PermissionError:
            pass

        # GROUP_QA 触发预算熔断（先用高限额失败在 embedder -> 触发 BudgetTrippedError 降级）
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_qa_tripped",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": "大肥鱼，今天讨论了什么？",
                }
            )
        )
        assert calls[-1][0] == "send_group_msg"
        assert "额度已达上限" in calls[-1][1]["message"] or "暂不可用" in calls[-1][1]["message"]
