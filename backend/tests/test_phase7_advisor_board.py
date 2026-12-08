"""Phase 7 自动化验收测试：双模技术顾问、灵感看板多卡组合与回流、时期切换与只读继承隔离。"""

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


def _make_phase7_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase7Password!2026",
        "jwt_secret_key": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase7-ws-token",
        "siliconflow_api_key": "sk-sf-secret-phase7-9988",
        "zhipu_api_key": "zp-secret-phase7-7766",
        "deepseek_api_key": "sk-ds-secret-phase7-5544",
        "backup_llm_api_key": "sk-bk-secret-phase7-3322",
        "finops_default_amount_limit_cny": 10.00,
        "finops_default_token_limit": 500_000,
        "finops_per_call_token_cap": 12_000,
        "finops_retry_backoff_sec": 0.0,
        "enable_scheduler": False,
        "feishu_enabled": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase7Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _det_vec(text_val: str, dim: int = 8) -> list[float]:
    vec = [0.05] * dim
    if any(k in text_val for k in ("架构", "总线", "方案", "孵化")):
        vec[0] = 0.92
        vec[1] = 0.28
    if any(k in text_val for k in ("底价", "私密", "执行")):
        vec[2] = 0.90
        vec[3] = 0.25
    return vec


def _make_mock_transport(
    *,
    counter: dict[str, int] | None = None,
    captured_chat_payloads: list[dict[str, Any]] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        raw = request.content.decode("utf-8") if request.content else "{}"
        payload = json.loads(raw or "{}")
        path = request.url.path

        if path.endswith("/embeddings"):
            if counter is not None:
                counter["embed_calls"] = counter.get("embed_calls", 0) + 1
            inp = payload.get("input", [])
            texts = [inp] if isinstance(inp, str) else list(inp)
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model") or "BAAI/bge-m3",
                    "data": [
                        {"object": "embedding", "index": i, "embedding": _det_vec(t)}
                        for i, t in enumerate(texts)
                    ],
                    "usage": {"prompt_tokens": 12, "total_tokens": 12},
                },
            )

        if counter is not None:
            counter["chat_calls"] = counter.get("chat_calls", 0) + 1
        if captured_chat_payloads is not None:
            captured_chat_payloads.append(payload)

        messages = payload.get("messages") or []
        sys_txt = str(messages[0].get("content", "")) if messages else ""
        user_txt = str(messages[-1].get("content", "")) if messages else ""

        if "JSON" in sys_txt and "cleaning_advice" in sys_txt:
            reply_content = json.dumps(
                {
                    "cleaning_advice": "建议拆出核心接口条款，删去寒暄句。",
                    "chunking_advice": "建议按 400 Tokens / Overlap 60 切分（short_note_v1）。",
                    "dual_track_advice": "检测到报价字样，建议移入右侧私密批注区。",
                    "tags_and_topic_advice": {
                        "suggested_topic": "协议演进",
                        "suggested_tags": ["协议", "重构"],
                    },
                    "principle_explanation": "语义单一且边界完整的切片能提高混合检索召回率。",
                    "follow_up_answer": f"已收到针对草稿的请教：{user_txt[:40]}",
                },
                ensure_ascii=False,
            )
        elif "多卡灵感组合创作主笔" in sys_prompt_safe(sys_txt):
            reply_content = (
                "# 跨时期架构融合草案\n\n"
                "综合要点：采用分层隔离架构 [公开｜公开架构卡]，同时内部成本上限控在预算内 [私密｜内部报价底线]。\n\n"
                "## 引用素材密级清单\n"
                "- [公开｜公开架构卡]\n"
                "- [私密｜内部报价底线]"
            )
        else:
            reply_content = (
                "【架构顾问建议】基于当前 25 张核心表与活跃索引指标，"
                "建议维持 SQLite WAL + 命名卷隔离；2C2G 上云直接迁移 `./data` 与 `.env` 即可。"
            )

        return httpx.Response(
            200,
            json={
                "model": payload.get("model") or "deepseek-chat",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": reply_content}}],
                "usage": {"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100},
            },
        )

    return httpx.MockTransport(handler)


def sys_prompt_safe(text_val: str) -> str:
    return text_val


def test_phase7_ast_isolation_and_zero_token_modules() -> None:
    """Code Law 1 & 2：验证公共/0-Token 模块在 AST 层面绝无违规导入。"""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    zero_token_files = [
        app_dir / "gateway" / "ops_parser.py",
        app_dir / "pipeline" / "noise_filter.py",
        app_dir / "services" / "ingest.py",
    ]
    forbidden_zero = {"openai", "anthropic", "google.genai", "requests", "aiohttp"}
    for fpath in zero_token_files:
        tree = ast.parse(fpath.read_text(encoding="utf-8"), filename=str(fpath))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(alias.name.startswith(fb) for fb in forbidden_zero), (
                        f"{fpath.name} 违规导入 {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(node.module.startswith(fb) for fb in forbidden_zero), (
                    f"{fpath.name} 违规导入 {node.module}"
                )

    for pub_file in [app_dir / "pipeline" / "public_retriever.py", app_dir / "memory" / "injector.py"]:
        tree = ast.parse(pub_file.read_text(encoding="utf-8"), filename=str(pub_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    assert alias.name not in {"PrivateVectorStore", "PrivateDebugRetriever"}
                assert "retriever" not in node.module or node.module.endswith("public_retriever")


def test_copilot_lazy_0token_gate_and_architect_sanitized_metrics(tmp_path: Path) -> None:
    """AC-P7-01/02/03：Co-pilot 懒加载 0-Token、私聊/群聊 /顾问权限与自知文档防爆 Cap + 脱敏。"""
    counter: dict[str, int] = {}
    captured_payloads: list[dict[str, Any]] = []
    app = create_app(
        settings=_make_phase7_settings(tmp_path, finops_per_call_token_cap=4200),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=_make_mock_transport(counter=counter, captured_chat_payloads=captured_payloads)
        ),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 1) 读历史、读 0-Token 指标与未传 explicit_trigger=True 时，LLM 调用次数严格为 0
        h_resp = client.get("/api/v1/advisor/copilot/history?doc_key=doc_alpha", headers=headers)
        assert h_resp.status_code == 200
        m_resp = client.get("/api/v1/advisor/architect/metrics", headers=headers)
        assert m_resp.status_code == 200
        metrics = m_resp.json()["metrics"]
        m_dump = json.dumps(metrics, ensure_ascii=False)
        for secret in ("sk-sf-secret", "StrongPhase7Password", "temp_extra_amount_cny", "remaining_amount_cny"):
            assert secret not in m_dump
        assert "process_memory" in metrics and "disk_usage" in metrics

        no_trigger = client.post(
            "/api/v1/advisor/copilot/ask",
            headers=headers,
            json={"explicit_trigger": False, "doc_key": "doc_alpha", "public_content_md": "测试草稿"},
        )
        assert no_trigger.status_code == 400
        assert counter.get("chat_calls", 0) == 0

        # 2) 显式点击【请教大肥鱼】-> 成功调用 TECH_ADVISOR 并写入 WEB_COPILOT 窗口
        cop_ok = client.post(
            "/api/v1/advisor/copilot/ask",
            headers=headers,
            json={
                "explicit_trigger": True,
                "doc_key": "doc_alpha",
                "title": "接入协议草案",
                "public_content_md": "这是正文内容，包含内部报价 8800 元。",
                "question": "请检查隐私与切片参数",
            },
        )
        assert cop_ok.status_code == 200
        cop_data = cop_ok.json()
        assert cop_data["degraded"] is False
        assert "cleaning_advice" in cop_data["advice"]
        assert cop_data["billing"] is not None
        sum_30d = client.get("/api/v1/finops/summary?days=30", headers=headers).json()
        assert any(m["module_name"] == "TECH_ADVISOR" for m in sum_30d["period_modules"])
        assert counter.get("chat_calls", 0) == 1

        # 确认 WEB_COPILOT 历史可读且不混入 QQ_GROUP / QQ_PRIVATE
        hist_after = client.get("/api/v1/advisor/copilot/history?doc_key=doc_alpha", headers=headers).json()
        assert hist_after["turn_count"] == 2
        assert hist_after["session_key"] == "web_copilot:doc_alpha"

        # 3) 模式 B Web 架构师在较窄 Cap (4200T) 下自动裁剪自知 docs/，绝不报 PER_CALL_TOKEN_CAP
        arch_ok = client.post(
            "/api/v1/advisor/architect/ask",
            headers=headers,
            json={
                "question": "请结合表结构 schema 与 2C2G 上云基线评估当前演进瓶颈",
                "session_id": "main",
                "include_metrics": True,
            },
        )
        assert arch_ok.status_code == 200
        adata = arch_ok.json()
        assert adata["degraded"] is False
        assert adata["token_budget"]["used"] <= adata["token_budget"]["cap"]
        assert adata["token_budget"]["cap"] < 4200
        assert len(adata["mounted_doc_sections"]) >= 1
        sent_sys = str(captured_payloads[-1]["messages"][0]["content"])
        assert "sk-sf-secret" not in sent_sys
        assert str(tmp_path) not in sent_sys

        # 4) QQ 群 /顾问 严禁触发模型调用（含主人），私聊非主人严拒，私聊主人正常响应
        app.state.onebot.connected = True
        ob_calls: list[tuple[str, dict[str, Any]]] = []

        async def _fake_call(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            ob_calls.append((action, params))
            return {"status": "ok", "retcode": 0}

        app.state.onebot.call_api = _fake_call  # type: ignore[method-assign]
        before_chats = counter.get("chat_calls", 0)
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_g_adv",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/顾问 检查内存指标",
                }
            )
        )
        assert "群聊禁呼" in ob_calls[-1][1]["message"]
        assert counter.get("chat_calls", 0) == before_chats

        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_p_adv_bad",
                    "user_id": "99999",
                    "sender": {"user_id": "99999", "nickname": "陌生人"},
                    "message": "/顾问 检查内存",
                }
            )
        )
        assert "仅系统主人" in ob_calls[-1][1]["message"]
        assert counter.get("chat_calls", 0) == before_chats

        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_p_adv_ok",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/顾问 看看2核2G部署建议",
                }
            )
        )
        assert counter.get("chat_calls", 0) == before_chats + 1
        assert "架构顾问" in ob_calls[-1][1]["message"]

        # 5) 预算熔断后，Co-pilot 与架构师优雅降级返回 0-Token 离线报告且 0 HTTP 异常
        with app.state.core_db.session() as s:
            s.execute(
                text(
                    "UPDATE finops_daily_budget "
                    "SET is_tripped = 1, tripped_reason = 'DAILY_AMOUNT_LIMIT'"
                )
            )
        cop_deg = client.post(
            "/api/v1/advisor/copilot/ask",
            headers=headers,
            json={"explicit_trigger": True, "doc_key": "doc_alpha", "public_content_md": "短文本"},
        )
        assert cop_deg.status_code == 200
        assert cop_deg.json()["degraded"] is True
        arch_deg = client.post(
            "/api/v1/advisor/architect/ask",
            headers=headers,
            json={"question": "看看水位", "session_id": "main"},
        )
        assert arch_deg.status_code == 200
        assert arch_deg.json()["degraded"] is True


def test_board_compose_backflow_and_phase_transition_inheritance(tmp_path: Path) -> None:
    """AC-P7-04/05/06/07/08：灵感看板多维筛选、混选红锁创作、双端回流、时期切换与只读继承过滤。"""
    counter: dict[str, int] = {}
    app = create_app(
        settings=_make_phase7_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=_make_mock_transport(counter=counter)),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        iso = app.state.isolation

        # 先在 Phase 6 验证 _scheduler_prefs 保存后，时期切换不会覆写它
        client.put(
            "/api/v1/evolution/scheduler/config",
            headers=headers,
            json={"group_proposal_enabled": True, "screen_batch_limit": 25},
        )

        # 1) 在默认 INCUBATION 时期发布 1 篇公开卡（附带同源 PRIVATE_NOTE）与 1 篇纯私密卡
        pub_doc = iso.save_dual_track(
            None,
            title="公开架构卡",
            public_content_md="孵化期公开架构讨论：模块化总线方案。",
            private_note_md="孵化期内部底价：总预算不超 5 万元。",
            visibility_scope="PUBLIC_GROUP",
            topic_name="架构演进",
            tags=["架构", "总线"],
            maturity_status="ADOPTED",
        )
        asyncio.run(iso.publish_document(pub_doc["id"], change_summary="pub inc"))

        priv_doc = iso.save_dual_track(
            None,
            title="内部报价底线",
            public_content_md="私密底线：采购折扣 8 折以内禁止外泄。",
            private_note_md="",
            visibility_scope="PRIVATE_OWNER",
            topic_name="商务保密",
            tags=["底价", "保密"],
            maturity_status="EMERGING",
        )
        asyncio.run(iso.publish_document(priv_doc["id"], change_summary="priv inc"))

        # 2) 切换时期为 EXECUTION（先不继承 INCUBATION），再发布 1 篇新时期公开文档
        trans1 = client.post(
            "/api/v1/system/phases/transition",
            headers=headers,
            json={
                "active_phase": "EXECUTION",
                "inherited_phases": [],
            },
        )
        assert trans1.status_code == 200
        assert trans1.json()["runtime_context"]["active_phase"] == "EXECUTION"
        sched_cfg = client.get("/api/v1/evolution/scheduler/config", headers=headers).json()
        assert sched_cfg["group_proposal_enabled"] is True
        assert sched_cfg["screen_batch_limit"] == 25

        exec_doc = iso.save_dual_track(
            None,
            title="执行期接口规范",
            public_content_md="执行期锁定 REST 接口协议，全面启用双端回流。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
            topic_name="接口规范",
            tags=["接口"],
            maturity_status="ADOPTED",
        )
        asyncio.run(iso.publish_document(exec_doc["id"], change_summary="pub exec"))

        # 不继承 INCUBATION 时，群公开检索仅召回 EXECUTION，不召回 INCUBATION
        pub_ret_no_inh = asyncio.run(
            app.state.pipeline_registry.get_public_retriever().retrieve("模块化总线", top_k=5)
        )
        assert all(h.phase == "EXECUTION" for h in pub_ret_no_inh.hits)
        assert all(h.doc_id != pub_doc["id"] for h in pub_ret_no_inh.hits)

        # 且系统通用 L0/L1 种子记忆在切换至 EXECUTION 后仍保持可用
        grp_bundle = asyncio.run(
            app.state.layered_injector.build_group_prompt(group_id="300030003", query="接口规范")
        )
        assert len(grp_bundle.l0_items) >= 1
        assert grp_bundle.provenance_summary["active_phase"] == "EXECUTION"

        # 3) 开启只读继承 INCUBATION -> 群/私检索召回 INCUBATION 文档并标注 INHERITED
        trans2 = client.post(
            "/api/v1/system/phases/transition",
            headers=headers,
            json={
                "active_phase": "EXECUTION",
                "inherited_phases": ["INCUBATION"],
            },
        )
        assert trans2.status_code == 200
        assert trans2.json()["runtime_context"]["inherited_phases"] == ["INCUBATION"]

        pub_ret_with_inh = asyncio.run(
            app.state.pipeline_registry.get_public_retriever().retrieve("模块化总线", top_k=5)
        )
        inc_hits = [h for h in pub_ret_with_inh.hits if h.doc_id == pub_doc["id"]]
        assert len(inc_hits) == 1
        assert inc_hits[0].phase == "INCUBATION"
        assert inc_hits[0].phase_relation == "INHERITED"

        # 4) 灵感看板 0-Token 多维筛选 vs 按需语义搜索
        embed_before = counter.get("embed_calls", 0)
        b_sql = client.get(
            "/api/v1/board/cards?tag=总线&phase_mode=CURRENT_AND_INHERITED&q=模块化",
            headers=headers,
        )
        assert b_sql.status_code == 200
        b_data = b_sql.json()
        assert b_data["search_mode"] == "sql_0token"
        assert counter.get("embed_calls", 0) == embed_before
        assert any(
            it["id"] == pub_doc["id"] and it["is_inherited_readonly"] and it["has_private_note"]
            for it in b_data["items"]
        )

        b_sem = client.get("/api/v1/board/cards?semantic_q=接口规范", headers=headers)
        assert b_sem.status_code == 200
        assert b_sem.json()["search_mode"] == "semantic"
        assert counter.get("embed_calls", 0) > embed_before

        # 5) 多卡组合创作（混入私密卡 -> 强制锁 PRIVATE_OWNER 并返回预警）+ Web 回流防混防线
        comp = client.post(
            "/api/v1/board/compose",
            headers=headers,
            json={
                "doc_ids": [pub_doc["id"], priv_doc["id"]],
                "compose_goal": "draft",
                "instruction": "整合架构与成本限制",
                "include_private_notes": True,
            },
        )
        assert comp.status_code == 200
        cdata = comp.json()
        assert cdata["has_private_mix"] is True
        assert cdata["recommended_scope"] == "PRIVATE_OWNER"
        assert "PRIVATE_OWNER" in (cdata["privacy_warning"] or "")
        assert "[公开｜" in cdata["draft_content_md"]
        assert "[私密｜" in cdata["draft_content_md"]

        # 含私密来源却未确认直接回流 PUBLIC_GROUP -> 400；保持 PRIVATE_OWNER 回流 -> 200 写 WEB_NOTE
        bf_block = client.post(
            "/api/v1/board/backflow",
            headers=headers,
            json={
                "title": cdata["draft_title"],
                "content_md": cdata["draft_content_md"],
                "visibility_scope": "PUBLIC_GROUP",
                "source_doc_ids": [pub_doc["id"], priv_doc["id"]],
                "confirm_mix_override": False,
            },
        )
        assert bf_block.status_code == 400

        bf_ok = client.post(
            "/api/v1/board/backflow",
            headers=headers,
            json={
                "title": cdata["draft_title"],
                "content_md": cdata["draft_content_md"],
                "visibility_scope": "PRIVATE_OWNER",
                "source_doc_ids": [pub_doc["id"], priv_doc["id"]],
                "topic_name": "架构演进",
            },
        )
        assert bf_ok.status_code == 200
        assert bf_ok.json()["source_type"] == "WEB_NOTE"
        assert bf_ok.json()["status"] == "UNPROCESSED"

        # 6) QQ 私聊 `/回流` 0-Token 捕获刚生成的私聊助手回复入私密待审箱
        app.state.onebot.connected = True
        ob_calls: list[tuple[str, dict[str, Any]]] = []

        async def _fake_call(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            ob_calls.append((action, params))
            return {"status": "ok", "retcode": 0}

        app.state.onebot.call_api = _fake_call  # type: ignore[method-assign]
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_p_adv_for_bf",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/顾问 总结部署要点",
                }
            )
        )
        chats_before_bf = counter.get("chat_calls", 0)
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_p_bf",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/回流 上云评估要点",
                }
            )
        )
        assert counter.get("chat_calls", 0) == chats_before_bf
        assert "0-Token" in ob_calls[-1][1]["message"]
        assert "PRIVATE_OWNER" in ob_calls[-1][1]["message"]

        # 7) 审校回归断言：status="ALL"、semantic_q+EXACT历史时期、PUBLIC卡附PRIVATE_NOTE子卡混选预警、confirm_mix_override放行
        b_all_status = client.get("/api/v1/board/cards?status=ALL&phase_mode=ALL", headers=headers)
        assert b_all_status.status_code == 200
        assert b_all_status.json()["total"] >= 3

        b_exact_sem = client.get(
            "/api/v1/board/cards?semantic_q=模块化&phase_mode=EXACT&phase=INCUBATION",
            headers=headers,
        )
        assert b_exact_sem.status_code == 200
        assert b_exact_sem.json()["search_mode"] == "semantic"
        assert any(it["id"] == pub_doc["id"] for it in b_exact_sem.json()["items"])

        comp_pub_pair_with_priv_note = client.post(
            "/api/v1/board/compose",
            headers=headers,
            json={
                "doc_ids": [pub_doc["id"], exec_doc["id"]],
                "compose_goal": "outline",
                "include_private_notes": True,
            },
        )
        assert comp_pub_pair_with_priv_note.status_code == 200
        assert comp_pub_pair_with_priv_note.json()["has_private_mix"] is True
        assert comp_pub_pair_with_priv_note.json()["recommended_scope"] == "PRIVATE_OWNER"

        bf_override = client.post(
            "/api/v1/board/backflow",
            headers=headers,
            json={
                "title": "人工脱敏确认公开回流稿",
                "content_md": "仅保留公开接口结论，已人工移除敏感底价。",
                "visibility_scope": "PUBLIC_GROUP",
                "source_doc_ids": [pub_doc["id"], priv_doc["id"]],
                "confirm_mix_override": True,
            },
        )
        assert bf_override.status_code == 200
        assert bf_override.json()["visibility_scope"] == "PUBLIC_GROUP"


def test_reviewer_phase7_regression_fixes(tmp_path: Path) -> None:
    """审校回归：指标调用次数非零、多形态密钥/路径脱敏、群聊回流0-Token拦截、群共识过滤待办时期。"""
    from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
    from app.pipeline.noise_filter import is_system_command_text
    from app.services.tech_advisor import TechAdvisorService

    raw_s = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abcdefg "
        "proxy=https://alice:topsecret@proxy.local:8080 "
        "api_key=real_secret_val path=D:/work/dafeiyu/secret.env"
    )
    sanitized = TechAdvisorService._sanitize_text(raw_s)
    assert "eyJhbGciOiJIUzI1NiJ9" not in sanitized
    assert "topsecret" not in sanitized
    assert "real_secret_val" not in sanitized
    assert "D:/work/dafeiyu/secret.env" not in sanitized

    assert is_system_command_text("回流：这是一句群聊回流测试") is True

    counter: dict[str, int] = {}
    app = create_app(
        settings=_make_phase7_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=_make_mock_transport(counter=counter)
        ),
    )
    with TestClient(app) as client:
        headers = _login_headers(client)

        # 先打 1 次系统顾问 LLM，再查 metrics 验证 calls > 0（而非 call_count 字段失配导致恒 0）
        ask_res = client.post(
            "/api/v1/advisor/architect/ask",
            headers=headers,
            json={"question": "检查 FinOps 模块调用统计"},
        )
        assert ask_res.status_code == 200
        metrics_res = client.get("/api/v1/advisor/architect/metrics", headers=headers)
        assert metrics_res.status_code == 200
        mods = metrics_res.json()["metrics"]["finops_30d_modules"]
        advisor_mod = next((m for m in mods if m["module_name"] == "TECH_ADVISOR"), None)
        assert advisor_mod is not None
        assert advisor_mod["calls"] >= 1

        # PrivateDebugRetriever 时期继承隔离验证
        iso = app.state.isolation
        d_inc = iso.save_dual_track(
            None,
            title="私密历史方案",
            public_content_md="",
            private_note_md="孵化期的私人架构备忘，包含私密边界约束。",
            visibility_scope="PRIVATE_OWNER",
            topic_name="架构演进",
        )
        asyncio.run(iso.publish_document(d_inc["id"], change_summary="pub inc"))
        client.post(
            "/api/v1/system/phases/transition",
            headers=headers,
            json={"active_phase": "EXECUTION", "inherited_phases": []},
        )
        priv_ret_no_inh = asyncio.run(
            app.state.pipeline_registry.get_debug_retriever().retrieve(
                "私人架构备忘", top_k=5, search_scope="PRIVATE_ONLY"
            )
        )
        assert all(h.doc_id != d_inc["id"] for h in priv_ret_no_inh.hits)

        # 群聊 `/回流` 0-Token 拦截验证 + GroupManager 导出共识过滤 todos 时期验证
        app.state.onebot.connected = True
        ob_calls: list[tuple[str, dict[str, Any]]] = []

        async def _fake_call(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            ob_calls.append((action, params))
            return {"status": "ok", "retcode": 0}

        app.state.onebot.call_api = _fake_call  # type: ignore[method-assign]
        chats_before = counter.get("chat_calls", 0)
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_grp_bf",
                    "group_id": "300030003",
                    "user_id": "400040004",
                    "sender": {"user_id": "400040004", "nickname": "群友"},
                    "message": "回流：把刚刚讨论写入看板",
                }
            )
        )
        assert counter.get("chat_calls", 0) == chats_before
        assert ob_calls[-1][0] == "send_group_msg"
        assert "私聊" in ob_calls[-1][1]["message"]

        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "INSERT INTO todos(id, agent_id, profile_id, group_id, phase, visibility_scope, title, status) "
                    "VALUES ('todo_old_inc', :aid, :pid, '300030003', 'INCUBATION', 'PUBLIC_GROUP', '过期孵化期公开待办', 'DRAFT')"
                ),
                {"aid": DEFAULT_AGENT_ID, "pid": DEFAULT_PROFILE_ID},
            )
        _, consensus_md = app.state.group_manager._export_public_consensus_doc("300030003", "")
        assert "过期孵化期公开待办" not in consensus_md

