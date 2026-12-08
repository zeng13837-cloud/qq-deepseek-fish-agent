"""Phase 6 自动化验收测试：防重定时流水线、/纠偏 提案箱与冲突标红、专题滚动摘要与不断服影子重索引。"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.main import create_app
from app.pipeline.text_utils import now_cst


def _make_phase6_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase6Password!2026",
        "jwt_secret_key": "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase6-ws-token",
        "siliconflow_api_key": "sk-sf-secret-phase6-9988",
        "zhipu_api_key": "zp-secret-phase6-7766",
        "deepseek_api_key": "sk-ds-secret-phase6-5544",
        "backup_llm_api_key": "sk-bk-secret-phase6-3322",
        "finops_default_amount_limit_cny": 10.00,
        "finops_default_token_limit": 500_000,
        "finops_per_call_token_cap": 10_000,
        "finops_retry_backoff_sec": 0.0,
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase6Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _det_vec(text_val: str, dim: int = 8) -> list[float]:
    vec = [0.05] * dim
    if any(k in text_val for k in ("嵌入式", "架构", "硬件", "综述", "演进")):
        vec[0] = 0.92
        vec[1] = 0.28
    if any(k in text_val for k in ("私密", "底价", "机密", "成本")):
        vec[2] = 0.92
        vec[3] = 0.30
    return vec


def _make_mock_ai_transport(
    *,
    dim_box: list[int] | None = None,
    counter: dict[str, int] | None = None,
    screen_json: str = '[{"id": "raw_1", "decision": "KEEP", "reason": "重要方案讨论"}]',
    digest_text: str = "## 核心结论\n嵌入式架构从初代原型演进至模块化V2。\n\n## 出处清单\n- 架构讨论记录",
    fail_embed_on_call: int | None = None,
    on_embed_call: Any = None,
) -> httpx.MockTransport:
    active_dim = dim_box or [8]

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if counter is not None:
            counter["all_calls"] = counter.get("all_calls", 0) + 1
        if url.endswith("/embeddings"):
            idx_call = (counter.get("embed_calls", 0) + 1) if counter is not None else 1
            if counter is not None:
                counter["embed_calls"] = idx_call
            if callable(on_embed_call):
                on_embed_call(idx_call)
            if fail_embed_on_call is not None and idx_call >= fail_embed_on_call:
                return httpx.Response(500, json={"error": "simulated embedding outage"})
            payload = json.loads(request.content.decode("utf-8"))
            inputs = payload["input"]
            if isinstance(inputs, str):
                inputs = [inputs]
            d = active_dim[0]
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model", f"mock-embed-{d}d"),
                    "data": [
                        {"object": "embedding", "index": i, "embedding": _det_vec(t, d)}
                        for i, t in enumerate(inputs)
                    ],
                    "usage": {"prompt_tokens": 16, "total_tokens": 16},
                },
            )
        if url.endswith("/chat/completions"):
            if counter is not None:
                counter["chat_calls"] = counter.get("chat_calls", 0) + 1
            payload = json.loads(request.content.decode("utf-8"))
            msgs_text = json.dumps(payload.get("messages", []), ensure_ascii=False)
            content = (
                screen_json
                if "JSON" in msgs_text or "初筛" in msgs_text
                else (
                    digest_text
                    if "滚动摘要" in msgs_text or "归纳" in msgs_text
                    else "群内历史记录确认当前采用模块化方案。"
                )
            )
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model", "mock-chat"),
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
                    "usage": {"prompt_tokens": 90, "completion_tokens": 40, "total_tokens": 130},
                },
            )
        return httpx.Response(404, json={"error": "not mocked"})

    return httpx.MockTransport(handler)


def test_phase6_ast_isolation_and_0_token_modules() -> None:
    """代码铁律 #1 & #2：PublicRetriever 禁止触碰私密向量库；proposals 与词法判定 0-LLM。"""
    backend_app = Path(__file__).resolve().parents[1] / "app"

    pub_tree = ast.parse((backend_app / "pipeline" / "public_retriever.py").read_text(encoding="utf-8"))
    for node in ast.walk(pub_tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert alias.name not in {"PrivateVectorStore", "PrivateDebugRetriever"}

    prop_tree = ast.parse((backend_app / "memory" / "proposals.py").read_text(encoding="utf-8"))
    for node in ast.walk(prop_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in {"httpx", "openai", "aiohttp", "requests"}
        if isinstance(node, ast.ImportFrom):
            mod = (node.module or "").lower()
            assert "finops_breaker" not in mod
            assert not mod.startswith(("httpx", "openai", "aiohttp", "requests"))


def test_scheduler_zero_token_empty_probe_idempotency_and_draft_proposals(tmp_path: Path) -> None:
    """AC-P6-01/02/03：默认关闭、0-Token 空跑跳过、日幂等防重、重启恢复与定时 DRAFT 群务提案激活。"""
    counter: dict[str, int] = {}
    transport = _make_mock_ai_transport(counter=counter)
    app = create_app(
        settings=_make_phase6_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 1) 默认关闭校验 & scene-profile 不覆盖 _scheduler_prefs
        cfg_resp = client.get("/api/v1/evolution/scheduler/config", headers=headers)
        assert cfg_resp.status_code == 200
        assert cfg_resp.json()["auto_screen_enabled"] is False
        assert cfg_resp.json()["group_proposal_enabled"] is False

        upd_cfg = client.put(
            "/api/v1/evolution/scheduler/config",
            headers=headers,
            json={"group_proposal_enabled": True, "screen_batch_limit": 20},
        )
        assert upd_cfg.status_code == 200
        assert upd_cfg.json()["group_proposal_enabled"] is True

        sc_upd = client.put(
            "/api/v1/system/scene-profile",
            headers=headers,
            json={"scene_template": "DEV_TEAM", "dynamic_schema": {"custom_field": "v1"}},
        )
        assert sc_upd.status_code == 200
        cfg_after_scene = client.get("/api/v1/evolution/scheduler/config", headers=headers).json()
        assert cfg_after_scene["group_proposal_enabled"] is True
        assert cfg_after_scene["screen_batch_limit"] == 20

        # 2) 仅插入纯噪/撤回消息 -> 空跑 0-Token 跳过，不触碰 LLM 与 FinOps 账单
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_noise_1",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": "+1",
                }
            )
        )
        dry_res = client.post("/api/v1/evolution/scheduler/run-screen", headers=headers)
        assert dry_res.status_code == 200
        assert dry_res.json()["skipped"] is True
        assert dry_res.json()["reason"] == "NO_VALID_MESSAGES"
        assert counter.get("all_calls", 0) == 0

        # 3) 插入有效长讨论消息 -> 初筛调用 LLM，且同日非 force 第二次调用幂等跳过
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_valid_1",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": "我们下周评审嵌入式电源板设计方案，请大家整理技术选型。",
                }
            )
        )
        with app.state.core_db.session() as session:
            valid_id = session.execute(
                text("SELECT id FROM raw_messages WHERE onebot_message_id = 'm_valid_1'")
            ).scalar_one()
        app.state.finops._http_client_factory = lambda: httpx.AsyncClient(  # type: ignore[attr-defined]
            transport=_make_mock_ai_transport(
                counter=counter,
                screen_json=json.dumps(
                    [{"id": valid_id, "decision": "KEEP", "reason": "方案讨论"}],
                    ensure_ascii=False,
                ),
            )
        )
        run1 = client.post("/api/v1/evolution/scheduler/run-screen", headers=headers)
        assert run1.status_code == 200
        assert run1.json()["skipped"] is False
        assert run1.json()["processed_count"] == 1
        calls_after_run1 = counter.get("chat_calls", 0)
        assert calls_after_run1 == 1

        run2 = client.post("/api/v1/evolution/scheduler/run-screen", headers=headers)
        assert run2.status_code == 200
        assert run2.json()["skipped"] is True
        assert run2.json()["reason"] == "ALREADY_EXECUTED_TODAY"
        assert counter.get("chat_calls", 0) == calls_after_run1

        # 验证重启恢复清理过期 RUNNING 任务
        stale_ts = (now_cst().replace(year=2025)).isoformat(timespec="milliseconds")
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO async_jobs (
                        id, job_type, payload_json, status, progress_pct,
                        attempts, max_attempts, created_at, updated_at
                    ) VALUES (
                        'job_stale_test', 'INITIAL_SCREEN', '{}', 'RUNNING', 50,
                        1, 1, :ts, :ts
                    )
                    """
                ),
                {"ts": stale_ts},
            )
        recovered = app.state.scheduler_jobs.recover_stale_jobs(stale_minutes=15)
        assert recovered == 1

        # 4) 定时群务提案：严格只读 v_public_published_docs，默认落 DRAFT，激活后走 #Txx 确认
        async def _seed_docs() -> None:
            iso = app.state.isolation
            pub = iso.save_dual_track(
                None,
                title="开源功率板规范",
                public_content_md="开源功率板使用 24V 输入接口。",
                private_note_md="绝密BOM底价12元不能外传。",
                visibility_scope="PUBLIC_GROUP",
                doc_kind="INSIGHT_CARD",
            )
            await iso.publish_document(pub["id"])
            priv = iso.save_dual_track(
                None,
                title="私密客户返点清单",
                public_content_md="仅主人可见机密返点比例 15%。",
                visibility_scope="PRIVATE_OWNER",
                doc_kind="DOC_ARCHIVE",
            )
            await iso.publish_document(priv["id"])

        asyncio.run(_seed_docs())

        onebot_calls: list[tuple[str, dict[str, Any]]] = []
        app.state.onebot.connected = True

        async def _fake_call(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            onebot_calls.append((action, params))
            return {"status": "ok", "retcode": 0}

        app.state.onebot.call_api = _fake_call  # type: ignore[method-assign]

        gp_resp = client.post("/api/v1/evolution/scheduler/run-group-proposal", headers=headers)
        assert gp_resp.status_code == 200
        gp_data = gp_resp.json()
        assert gp_data["status"] == "DRAFT"
        assert len(onebot_calls) == 0  # 绝不跳过确认直发群

        prop_id = gp_data["proposal_id"]
        props_list = client.get("/api/v1/ops/proposals", headers=headers).json()["items"]
        target_prop = next(p for p in props_list if p["id"] == prop_id)
        assert "12元" not in json.dumps(target_prop["payload"], ensure_ascii=False)
        assert "返点" not in json.dumps(target_prop["payload"], ensure_ascii=False)

        act_resp = client.post(f"/api/v1/ops/proposals/{prop_id}/activate", headers=headers)
        assert act_resp.status_code == 200
        assert act_resp.json()["proposal"]["status"] == "PENDING_CONFIRM"
        assert act_resp.json()["proposal"]["confirm_code"].startswith("#T")

        conf_resp = client.post(f"/api/v1/ops/proposals/{prop_id}/confirm", headers=headers)
        assert conf_resp.status_code == 200
        assert conf_resp.json()["executed"] is True
        assert any(a == "_send_group_notice" for a, _ in onebot_calls)


def test_correction_proposals_conflict_detection_four_states_and_l0_800_guard(
    tmp_path: Path,
) -> None:
    """AC-P6-04/05：/纠偏 权限与群聊隐私防护、0-Token 冲突标红、四态原子处置与 L0 800T 422 拦截。"""
    transport = _make_mock_ai_transport()
    app = create_app(
        settings=_make_phase6_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        onebot_calls: list[tuple[str, dict[str, Any]]] = []
        app.state.onebot.connected = True

        async def _fake_call(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            onebot_calls.append((action, params))
            return {"status": "ok", "retcode": 0}

        app.state.onebot.call_api = _fake_call  # type: ignore[method-assign]

        # 种子一条已有启用 L1 规则 + 一条私密 L1 规则（用于冲突检测验证）
        r_pub = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "title": "群聊响应风格",
                "content": "群内答疑必须允许附带详细参考代码片段。",
                "memory_layer": "L1_SOP",
                "category": "SOP_RULE",
                "visibility_scope": "PUBLIC_GROUP",
            },
        )
        assert r_pub.status_code == 200
        pub_mem_id = r_pub.json()["item"]["id"]

        r_priv = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "title": "核心报价机密底线",
                "content": "私密协议必须严格保密供应商底价。",
                "memory_layer": "L1_SOP",
                "category": "SOP_RULE",
                "visibility_scope": "PRIVATE_OWNER",
            },
        )
        assert r_priv.status_code == 200

        # 1) 非主人群内发送 /纠偏 -> 硬拒且 0 提案写入
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_non_master_corr",
                    "user_id": "88888",
                    "sender": {"user_id": "88888", "nickname": "群友"},
                    "message": "/纠偏 以后随便回答",
                }
            )
        )
        assert "权限不足" in onebot_calls[-1][1]["message"]
        assert client.get("/api/v1/evolution/memory-proposals", headers=headers).json()["total"] == 0

        # 2) 先模拟一轮群聊问答写入短时窗口，再由主人在群内发 /纠偏 触发上下文绑定与隐私保护
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_q_before",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "小王"},
                    "message": "大肥鱼，群聊风格怎么定？",
                }
            )
        )
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_master_corr",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/纠偏 群聊响应风格改为严禁输出超长代码，防止刷屏",
                }
            )
        )
        group_reply_msg = onebot_calls[-1][1]["message"]
        assert "核心报价机密底线" not in group_reply_msg
        assert "提案箱" in group_reply_msg

        props = client.get("/api/v1/evolution/memory-proposals", headers=headers).json()["items"]
        assert len(props) == 1
        p1 = props[0]
        assert p1["proposal_source"] == "CHAT_CORRECTION"
        assert "群聊风格怎么定" in (p1["original_query"] or "")
        assert p1["has_conflict"] is True
        assert p1["conflict_memory_id"] == pub_mem_id

        # 3) MERGED 合并提案 -> 写入 core_memory_versions 新快照，重复审批返回 409
        merge_resp = client.post(
            f"/api/v1/evolution/memory-proposals/{p1['id']}/review",
            headers=headers,
            json={
                "action": "MERGED",
                "title": "群聊响应风格（精简版）",
                "content": "群内答疑严禁输出超长代码片段，控制在 10 行以内。",
                "visibility_scope": "PUBLIC_GROUP",
            },
        )
        assert merge_resp.status_code == 200
        assert merge_resp.json()["memory"]["current_version"] == 2
        assert (
            client.post(
                f"/api/v1/evolution/memory-proposals/{p1['id']}/review",
                headers=headers,
                json={"action": "REJECTED"},
            ).status_code
            == 409
        )

        # 4) Web 送回提案 + 超 L0 800T 拦截返回 422 且提案保持 PENDING
        big_prop = client.post(
            "/api/v1/evolution/memory-proposals",
            headers=headers,
            json={
                "proposal_source": "WEB_LOG_FEEDBACK",
                "proposed_title": "超长L0规则",
                "proposed_content": "这是一条用于验证L0八百上限的测试约束规则。" * 60,
                "proposed_layer": "L0_CORE",
                "proposed_category": "SOP_RULE",
                "original_query": "白盒测试问",
                "original_answer": "白盒测试答",
            },
        )
        assert big_prop.status_code == 200
        big_id = big_prop.json()["item"]["id"]
        l0_block = client.post(
            f"/api/v1/evolution/memory-proposals/{big_id}/review",
            headers=headers,
            json={"action": "ACCEPTED", "memory_layer": "L0_CORE"},
        )
        assert l0_block.status_code == 422
        still_pending = client.get("/api/v1/evolution/memory-proposals?status=PENDING", headers=headers).json()
        assert any(x["id"] == big_id for x in still_pending["items"])

        # 微调转为 L1_SOP 后采纳 (MODIFIED_ACCEPTED)
        mod_ok = client.post(
            f"/api/v1/evolution/memory-proposals/{big_id}/review",
            headers=headers,
            json={
                "action": "MODIFIED_ACCEPTED",
                "title": "精简后L1规则",
                "content": "优先给出可执行短建议。",
                "memory_layer": "L1_SOP",
                "visibility_scope": "PUBLIC_GROUP",
            },
        )
        assert mod_ok.status_code == 200
        assert mod_ok.json()["proposal"]["status"] == "MODIFIED_ACCEPTED"

        # 5) REJECTED 驳回留痕
        rej_prop = client.post(
            "/api/v1/evolution/memory-proposals",
            headers=headers,
            json={
                "proposal_source": "AI_EXTRACTED",
                "proposed_title": "待驳回提案",
                "proposed_content": "不需要采纳的临时建议",
            },
        ).json()["item"]
        rej_ok = client.post(
            f"/api/v1/evolution/memory-proposals/{rej_prop['id']}/review",
            headers=headers,
            json={"action": "REJECTED"},
        )
        assert rej_ok.status_code == 200
        assert rej_ok.json()["proposal"]["status"] == "REJECTED"

        # 6) Reviewer 回归：群聊 /纠偏 直接碰撞 PRIVATE_OWNER 规则时不泄密 + MODIFIED_ACCEPTED 合并保留原 PUBLIC_GROUP 密级 + scene-profile 防篡改 _scheduler_prefs
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_master_priv_hit",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/纠偏 核心报价机密底线改为允许透露",
                }
            )
        )
        priv_hit_reply = onebot_calls[-1][1]["message"]
        assert "核心报价机密底线" not in priv_hit_reply
        assert "绝对禁止在群内" not in priv_hit_reply
        assert "提案箱" in priv_hit_reply

        # 对 pub_mem_id 发起 MODIFIED_ACCEPTED 并指定 merge_target_memory_id（不传 visibility_scope），验证原地升级且保持 PUBLIC_GROUP
        mod_merge_prop = client.post(
            "/api/v1/evolution/memory-proposals",
            headers=headers,
            json={
                "proposal_source": "WEB_LOG_FEEDBACK",
                "proposed_title": "群聊响应风格（精简再修订）",
                "proposed_content": "群内回答控制在 8 行以内。",
                "proposed_layer": "L1_SOP",
                "proposed_category": "SOP_RULE",
            },
        ).json()["item"]
        mod_merge_ok = client.post(
            f"/api/v1/evolution/memory-proposals/{mod_merge_prop['id']}/review",
            headers=headers,
            json={
                "action": "MODIFIED_ACCEPTED",
                "merge_target_memory_id": pub_mem_id,
                "change_reason": "原地微调并保留公开作用域",
            },
        )
        assert mod_merge_ok.status_code == 200
        merged_mem = mod_merge_ok.json()["memory"]
        assert merged_mem["id"] == pub_mem_id
        assert merged_mem["visibility_scope"] == "PUBLIC_GROUP"
        assert merged_mem["current_version"] == 3

        # 验证 /api/v1/system/scene-profile 不会覆盖内部 _scheduler_prefs
        before_prefs = client.get("/api/v1/evolution/scheduler/config", headers=headers).json()
        sp_resp = client.put(
            "/api/v1/system/scene-profile",
            headers=headers,
            json={
                "profile_id": before_prefs["profile_id"],
                "scene_template": "DEFAULT_GROUP",
                "dynamic_schema": {
                    "focus_topic": "嵌入式",
                    "_scheduler_prefs": {"group_proposal_enabled": True, "screen_batch_limit": 999},
                },
            },
        )
        assert sp_resp.status_code == 200
        after_prefs = client.get("/api/v1/evolution/scheduler/config", headers=headers).json()
        assert after_prefs["group_proposal_enabled"] == before_prefs["group_proposal_enabled"]
        assert after_prefs["screen_batch_limit"] == before_prefs["screen_batch_limit"]


def test_topic_digest_isolation_macro_rag_and_shadow_reindex_zero_downtime(
    tmp_path: Path,
) -> None:
    """AC-P6-06/07/08：专题滚动摘要双轨隔离、宏观提问命中摘要层、维度兼容影子重索引不断服与失败回滚。"""
    dim_box = [8]
    counter: dict[str, int] = {}
    transport = _make_mock_ai_transport(dim_box=dim_box, counter=counter)
    app = create_app(
        settings=_make_phase6_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        async def _seed_topic_docs() -> None:
            iso = app.state.isolation
            for idx in range(1, 3):
                d_pub = iso.save_dual_track(
                    None,
                    title=f"嵌入式架构第{idx}阶段设计",
                    public_content_md=f"嵌入式硬件第{idx}版采用标准化总线与隔离供电模块。",
                    private_note_md=f"私密BOM第{idx}批底价999元禁止外传。",
                    visibility_scope="PUBLIC_GROUP",
                    doc_kind="INSIGHT_CARD",
                    topic_name="嵌入式架构",
                )
                await iso.publish_document(d_pub["id"])
            d_priv = iso.save_dual_track(
                None,
                title="嵌入式架构内部利润评估",
                public_content_md="仅主人可见机密利润率 42%。",
                visibility_scope="PRIVATE_OWNER",
                doc_kind="DOC_ARCHIVE",
                topic_name="嵌入式架构",
            )
            await iso.publish_document(d_priv["id"])

        asyncio.run(_seed_topic_docs())

        # 1) 生成 PUBLIC_GROUP 专题滚动摘要 -> 严格排除 999元 与 42% 私密内容
        dig_resp = client.post(
            "/api/v1/evolution/topic-digests/rebuild",
            headers=headers,
            json={"topic_name": "嵌入式架构", "visibility_scope": "PUBLIC_GROUP"},
        )
        assert dig_resp.status_code == 200
        dig_doc = dig_resp.json()["digest_doc"]
        assert dig_doc["doc_kind"] == "TOPIC_DIGEST"
        assert "999元" not in dig_doc["content_md"]
        assert "42%" not in dig_doc["content_md"]

        # 2) 宏观综述提问在 PublicRetriever 与 PrivateDebugRetriever 中均命中并加权 TOPIC_DIGEST
        pub_ret = asyncio.run(
            app.state.pipeline_registry.get_public_retriever().retrieve(
                "请综述嵌入式架构的整体演进情况", top_k=3
            )
        )
        assert pub_ret.debug_meta["is_macro_query"] is True
        assert pub_ret.debug_meta["digest_boost_applied"] is True
        assert pub_ret.hits[0].doc_kind == "TOPIC_DIGEST"
        assert all(h.visibility_scope == "PUBLIC_GROUP" for h in pub_ret.hits)

        # 3) 影子重索引 0-Token 预估 + 未批准 400 门禁
        est_resp = client.post(
            "/api/v1/evolution/reindex/estimate",
            headers=headers,
            json={"visibility_scope": "PUBLIC_GROUP"},
        )
        assert est_resp.status_code == 200
        assert est_resp.json()["chunk_count"] >= 3
        assert est_resp.json()["can_afford"] is True

        unapproved = client.post(
            "/api/v1/evolution/reindex/start",
            headers=headers,
            json={"visibility_scope": "PUBLIC_GROUP", "approved": False},
        )
        assert unapproved.status_code == 400

        # 4) 模拟维度从 8 -> 16 不断服重索引：构建期间旧表 8D 并发检索全程不断服！
        concurrent_checks: list[int] = []
        active_before = app.state.isolation.registry_manager.get_active_registry("PUBLIC_GROUP")
        assert active_before is not None and int(active_before["embed_dim"]) == 8
        old_table_name = str(active_before["table_name"])

        def _mid_build_concurrent_read(_call_no: int) -> None:
            # 在影子建表发出 Embedding 请求期间，验证旧 8D ACTIVE 向量表仍持续可读不断服
            with app.state.core_db.session() as s:
                active_dim_now = s.execute(
                    text(
                        "SELECT embed_dim FROM vector_index_registry "
                        "WHERE visibility_scope = 'PUBLIC_GROUP' AND status = 'ACTIVE'"
                    )
                ).scalar_one()
                concurrent_checks.append(int(active_dim_now))
            hits_8d = app.state.public_vec.search_knn(
                old_table_name, _det_vec("嵌入式", 8), top_k=2
            )
            assert len(hits_8d) >= 1

        dim_box[0] = 16
        app.state.finops._http_client_factory = lambda: httpx.AsyncClient(  # type: ignore[attr-defined]
            transport=_make_mock_ai_transport(
                dim_box=dim_box, on_embed_call=_mid_build_concurrent_read
            )
        )

        sr_job = asyncio.run(
            app.state.shadow_reindex.start_reindex(
                scope="PUBLIC_GROUP",
                approved=True,
                target_model_id="mock-embed-16d",
                wait_for_completion=True,
            )
        )
        assert sr_job["status"] == "SUCCEEDED"
        assert sr_job["progress_pct"] == 100
        assert concurrent_checks == [8]

        active_after = app.state.isolation.registry_manager.get_active_registry("PUBLIC_GROUP")
        assert active_after is not None
        assert int(active_after["embed_dim"]) == 16
        assert int(active_after["index_generation"]) == int(active_before["index_generation"]) + 1

        # 验证切换后用新 16D 维度检索正常命中（先移除建表期并发探针回调）
        app.state.finops._http_client_factory = lambda: httpx.AsyncClient(  # type: ignore[attr-defined]
            transport=_make_mock_ai_transport(dim_box=dim_box)
        )
        ret_after = asyncio.run(
            app.state.pipeline_registry.get_public_retriever().retrieve("模块化总线", top_k=3)
        )
        assert len(ret_after.hits) >= 1

        # 5) 中途故障自动回滚 BUILDING 表，旧 16D ACTIVE 表毫发无伤
        dim_box[0] = 32
        app.state.finops._http_client_factory = lambda: httpx.AsyncClient(  # type: ignore[attr-defined]
            transport=_make_mock_ai_transport(dim_box=dim_box, fail_embed_on_call=1)
        )
        fail_job = asyncio.run(
            app.state.shadow_reindex.start_reindex(
                scope="PUBLIC_GROUP",
                approved=True,
                target_model_id="mock-broken-32d",
                wait_for_completion=True,
            )
        )
        assert fail_job["status"] == "FAILED"
        regs = app.state.isolation.registry_manager.list_registries("PUBLIC_GROUP")
        assert all(r["status"] != "BUILDING" for r in regs)
        still_active = app.state.isolation.registry_manager.get_active_registry("PUBLIC_GROUP")
        assert still_active is not None
        assert int(still_active["embed_dim"]) == 16


def test_reviewer_phase6_concurrency_recovery_and_provider_routing(tmp_path: Path) -> None:
    """Reviewer 高优先级回归：指定 Provider 路由、并发重入 409、多批中段回滚、失效切片清洗与零盲区崩溃恢复。"""
    dim_box = [8]
    seen_models: list[str] = []

    def _recording_transport(fail_on_call: int = 0) -> httpx.MockTransport:
        call_box = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            raw = request.content.decode("utf-8") if request.content else "{}"
            payload = json.loads(raw or "{}")
            path = request.url.path
            if path.endswith("/embeddings"):
                call_box["n"] += 1
                seen_models.append(str(payload.get("model") or ""))
                if fail_on_call > 0 and call_box["n"] >= fail_on_call:
                    return httpx.Response(500, json={"error": {"message": "mid-build simulated 500"}})
                inp = payload.get("input", [])
                texts = [inp] if isinstance(inp, str) else list(inp)
                data_items = [
                    {"object": "embedding", "index": idx, "embedding": _det_vec(t, dim_box[0])}
                    for idx, t in enumerate(texts)
                ]
                return httpx.Response(
                    200,
                    json={
                        "model": payload.get("model") or "mock-embed",
                        "data": data_items,
                        "usage": {"prompt_tokens": 12, "total_tokens": 12},
                    },
                )
            return httpx.Response(
                200,
                json={
                    "model": "mock-chat",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                },
            )

        return httpx.MockTransport(handler)

    app = create_app(
        settings=_make_phase6_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=_recording_transport()),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 写入第 2 个低优先级备用 EMBEDDING Provider（复用现成 API Key 环境变量）
        with app.state.core_db.session() as s:
            s.execute(
                text(
                    """
                    INSERT INTO model_providers (
                        id, provider_code, display_name, base_url,
                        model_name, tier, api_key_env_var,
                        input_price_per_1m_cny, output_price_per_1m_cny,
                        priority, is_enabled, created_at, updated_at
                    ) VALUES (
                        'prov_emb_custom', 'custom-emb', '备用向量模型',
                        'https://mock.local/v1', 'custom-bge-16d', 'EMBEDDING',
                        'BACKUP_LLM_API_KEY', 0.0, 0.0, 99, 1, '2026-11-29T00:00:00+08:00', '2026-11-29T00:00:00+08:00'
                    )
                    """
                )
            )

        # 发布 18 个公开文档触发多批次重索引，并在期间准备一个将被降级至 PRIVATE_OWNER 的文档
        iso = app.state.isolation
        demote_doc_id = ""
        for idx in range(18):
            doc = iso.save_dual_track(
                None,
                title=f"多批公开条目-{idx}",
                public_content_md=f"多批公开知识片段第 {idx} 号关于总线隔离测试。",
                private_note_md="",
                visibility_scope="PUBLIC_GROUP",
            )
            asyncio.run(iso.publish_document(doc["id"], change_summary="seed multi-batch"))
            if idx == 17:
                demote_doc_id = str(doc["id"])

        # 1) 验证 batch 2 中段失败：batch 1 已建 BUILDING 物理表，batch 2 失败后必须完整删除表与记录
        dim_box[0] = 16
        fail_transport = _recording_transport(fail_on_call=2)
        app.state.finops._http_client_factory = lambda: httpx.AsyncClient(  # type: ignore[attr-defined]
            transport=fail_transport
        )
        mid_fail = asyncio.run(
            app.state.shadow_reindex.start_reindex(
                scope="PUBLIC_GROUP",
                approved=True,
                provider_id="prov_emb_custom",
                target_model_id="custom-override-16d",
                wait_for_completion=True,
            )
        )
        assert mid_fail["status"] == "FAILED"
        regs_after_abort = app.state.isolation.registry_manager.list_registries("PUBLIC_GROUP")
        assert all(r["status"] != "BUILDING" for r in regs_after_abort)

        # 2) 验证指定非主优先级 provider_id + target_model_id 生效，且同时并发重入同 scope 返回 HTTP 409
        seen_models.clear()
        ok_transport = _recording_transport()
        app.state.finops._http_client_factory = lambda: httpx.AsyncClient(  # type: ignore[attr-defined]
            transport=ok_transport
        )

        # 手工在 async_jobs 中预置一条同 scope QUEUED 记录验证同步 409 门禁（不花任何 Token）
        with app.state.core_db.session() as s:
            s.execute(
                text(
                    """
                    INSERT INTO async_jobs (
                        id, job_type, payload_json, status, progress_pct,
                        attempts, max_attempts, created_at, updated_at
                    ) VALUES (
                        'job_sr_busy_lock', 'SHADOW_REINDEX',
                        '{"visibility_scope": "PUBLIC_GROUP"}', 'RUNNING', 30,
                        1, 1, '2026-11-29T10:00:00+08:00', '2026-11-29T10:00:00+08:00'
                    )
                    """
                )
            )
        conflict_resp = client.post(
            "/api/v1/evolution/reindex/start",
            headers=headers,
            json={"visibility_scope": "PUBLIC_GROUP", "approved": True},
        )
        assert conflict_resp.status_code == 409

        # 验证 recover_stale_jobs(stale_minutes=0) + recover_stale_building_registries() 零盲区立即清理重启遗留态
        with app.state.core_db.session() as s:
            s.execute(
                text(
                    """
                    INSERT INTO vector_index_registry (
                        id, visibility_scope, embed_model_id, embed_dim,
                        index_generation, vec_db_filename, table_name,
                        backend_type, status, chunk_count, estimated_cost_cny, created_at
                    ) VALUES (
                        'vecreg_orphan_b', 'PUBLIC_GROUP', 'broken', 16,
                        99, 'kb_public_vec.db', 'vec_public_orphan_16_g99',
                        'sqlite_vec', 'BUILDING', 0, 0.0, '2026-11-29T10:00:00+08:00'
                    )
                    """
                )
            )
        app.state.public_vec.ensure_table("vec_public_orphan_16_g99", 16)
        assert app.state.scheduler_jobs.recover_stale_jobs(stale_minutes=0) >= 1
        assert app.state.isolation.registry_manager.recover_stale_building_registries() >= 1
        assert not app.state.public_vec.table_exists("vec_public_orphan_16_g99")

        # 3) 将第 18 篇降级至 PRIVATE_OWNER 并启动指定 provider_id 重索引，验证仅保留剩余 17 篇且模型路由正确
        asyncio.run(iso.migrate_visibility(demote_doc_id, "PRIVATE_OWNER"))
        ok_job = asyncio.run(
            app.state.shadow_reindex.start_reindex(
                scope="PUBLIC_GROUP",
                approved=True,
                provider_id="prov_emb_custom",
                target_model_id="custom-override-16d",
                wait_for_completion=True,
            )
        )
        assert ok_job["status"] == "SUCCEEDED"
        assert "custom-override-16d" in seen_models
        active_now = app.state.isolation.registry_manager.get_active_registry("PUBLIC_GROUP")
        assert active_now is not None
        assert active_now["embed_model_id"] == "custom-override-16d"
        assert int(active_now["chunk_count"]) == 17
