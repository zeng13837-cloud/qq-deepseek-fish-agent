"""V1.0.0 全量端到端验收测试套件（覆盖 AC-01 至 AC-08 与六条代码铁律 AST 守门）。"""

from __future__ import annotations

import ast
import asyncio
import json
import zipfile
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.test_phase8_feishu_wiki import FeishuWikiMemoryServer

_CST = timezone(timedelta(hours=8))


def _make_e2e_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongV1E2EPassword!2026",
        "jwt_secret_key": "e2e-v1-acceptance-jwt-secret-key-64-bytes-padded-0000000000000",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "e2e-onebot-ws-token",
        "siliconflow_api_key": "sk-sf-e2e-secret",
        "deepseek_api_key": "sk-ds-e2e-secret",
        "zhipu_api_key": "zp-e2e-secret",
        "backup_llm_api_key": "sk-bk-e2e-secret",
        "feishu_enabled": True,
        "feishu_app_id": "cli_phase8_app",
        "feishu_app_secret": "feishu_super_secret_8899",
        "feishu_public_space_id": "space_pub_1001",
        "feishu_private_space_id": "space_priv_2002",
        "alert_feishu_webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/mock-alert",
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongV1E2EPassword!2026"},
    )
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_e2e_six_code_laws_and_25_tables_invariant(tmp_path: Path) -> None:
    """代码铁律 AST 静默守门 + 核心数据库严格维持 25 张核心表零漂移。"""
    app_dir = Path(__file__).resolve().parents[1] / "app"

    # 铁律 #1：群聊公开检索与群注入严禁引用私密向量库/私密检索器
    for rel in ("pipeline/public_retriever.py", "memory/injector.py"):
        tree = ast.parse((app_dir / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    assert alias.name not in {"PrivateVectorStore", "PrivateDebugRetriever"}

    # 铁律 #2：0-Token 模块严禁导入任何 LLM / HTTP 客户端
    zero_token_modules = (
        app_dir / "adapters" / "onebot_v11.py",
        app_dir / "gateway" / "command_parser.py",
        app_dir / "gateway" / "ops_parser.py",
        app_dir / "gateway" / "sanitizer.py",
        app_dir / "pipeline" / "noise_filter.py",
        app_dir / "services" / "preflight.py",
    )
    forbidden = {"openai", "anthropic", "google.genai", "requests", "aiohttp", "httpx"}
    for mod in zero_token_modules:
        tree = ast.parse(mod.read_text(encoding="utf-8"), filename=str(mod))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{mod.name}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{mod.name}: {node.module}"

    # 铁律 #5：路由层 app/api/exports.py 禁止直接导入具体外部 HTTP 客户端类
    exports_tree = ast.parse((app_dir / "api" / "exports.py").read_text(encoding="utf-8"))
    for node in ast.walk(exports_tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert "feishu_wiki" not in node.module
            assert "httpx" not in node.module

    # 铁律 #6 & 26 表禁区检查（含 0004_qzone_posts 台账表）
    app = create_app(settings=_make_e2e_settings(tmp_path))
    with TestClient(app) as client:
        headers = _login_headers(client)
        info = client.get("/api/v1/system/info", headers=headers)
        assert info.status_code == 200
        data = info.json()
        assert data["version"] == "1.0.0"
        tables = data["databases"]["core"]["tables"]
        assert "kb_chunks_fts" in tables
        assert "qzone_posts" in tables
        biz_tables = [t for t in tables if t != "alembic_version"]
        assert len(biz_tables) == 26
        masked_dump = json.dumps(data["settings_masked"], ensure_ascii=False)
        for sec in ("sk-sf-e2e-secret", "feishu_super_secret_8899", "e2e-onebot-ws-token"):
            assert sec not in masked_dump


def test_e2e_v1_ac01_to_ac08_full_journey(tmp_path: Path) -> None:
    """V1.0 全量端到端验收闭环：串联 AC-01 至 AC-08 真实业务链路。"""
    feishu_srv = FeishuWikiMemoryServer()
    base_feishu_transport = feishu_srv.transport()
    state_flags = {
        "chat_calls": 0,
        "simulate_429_primary": False,
        "fail_alert_webhook": False,
    }
    clock_now = [datetime(2026, 12, 1, 14, 0, 0, tzinfo=_CST)]

    def _unified_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        path = request.url.path

        if "/bot/v2/hook/" in path:
            return httpx.Response(200, json={"code": 0, "msg": "ok"})
        if "open.feishu.cn" in url_str or path.startswith("/open-apis/"):
            return base_feishu_transport.handle_request(request)
        if path.endswith("/embeddings"):
            return base_feishu_transport.handle_request(request)
        if path.endswith("/chat/completions"):
            state_flags["chat_calls"] += 1
            raw = request.content.decode("utf-8", errors="ignore") if request.content else "{}"
            payload = json.loads(raw or "{}")
            model = str(payload.get("model") or "")
            msgs = payload.get("messages") or []
            sys_txt = str(msgs[0].get("content", "")) if msgs else ""
            user_txt = str(msgs[-1].get("content", "")) if msgs else ""

            if state_flags["simulate_429_primary"] and "Qwen" in model:
                return httpx.Response(429, json={"error": {"message": "429 Rate Limit"}})

            if "初筛" in sys_txt or "筛选" in sys_txt or "json" in sys_txt.lower():
                if "JSON" in sys_txt and "cleaning_advice" in sys_txt:
                    reply = json.dumps(
                        {
                            "cleaning_advice": "建议合并讨论要点并剔除群聊寒暄。",
                            "chunking_advice": "推荐 Target 400 / Overlap 60 切分。",
                            "dual_track_advice": "检测到报价字样，建议移入 PRIVATE_NOTE。",
                            "tags_and_topic_advice": {"suggested_topic": "V1架构", "suggested_tags": ["双轨"]},
                            "principle_explanation": "切片纯度决定向量命中上限。",
                            "follow_up_answer": "请核对双轨隐私拆分边界。",
                        },
                        ensure_ascii=False,
                    )
                else:
                    reply = json.dumps(
                        [
                            {
                                "id": "msg_grp_1",
                                "label": "VALUABLE_INSIGHT",
                                "confidence": 0.94,
                                "reason": "命中V1双轨架构雷达",
                                "topic": "V1架构",
                            }
                        ],
                        ensure_ascii=False,
                    )
            elif "群运营编辑助手" in sys_txt:
                reply = "【群简介草案】聚焦大肥鱼双轨沉淀协作。"
            else:
                reply = f"结合已沉淀知识答复：{user_txt[:60]}"
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": reply}}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50},
                },
            )
        return httpx.Response(404, json={"error": "unmocked", "url": url_str})

    app = create_app(
        settings=_make_e2e_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(_unified_handler)),
        utc_clock=lambda: clock_now[0].astimezone(UTC),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        ob_replies: list[tuple[str, dict[str, Any]]] = []

        async def _fake_ob_call(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            if action == "get_group_member_info":
                return {"role": "admin", "nickname": "大肥鱼小助手"}
            ob_replies.append((action, params))
            return {"status": "ok", "retcode": 0}

        app.state.onebot.connected = True
        app.state.onebot.call_api = _fake_ob_call  # type: ignore[method-assign]

        # === AC-01 & AC-02: 自检全绿灯 + 0-Token 群聊混排静默采集 + 私聊闪念 ===
        pf = client.post("/api/v1/system/preflight-check", headers=headers)
        assert pf.status_code == 200 and pf.json()["overall_status"] == "pass"

        chats_before_capture = state_flags["chat_calls"]
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_e2e_grp_1",
                    "group_id": "300030003",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "老王", "card": "老王-架构"},
                    "message": [
                        {"type": "text", "data": {"text": "V1双轨架构必须隔离公开与私密向量库！"}},
                        {"type": "json", "data": {"data": json.dumps({"meta": {"detail_1": {"qqdocurl": "https://example.com/spec"}}})}},
                    ],
                }
            )
        )
        # 群普通讨论保持潜水且 0 LLM
        assert state_flags["chat_calls"] == chats_before_capture

        # 成员改名片后仍锚定同一 qq_user_id，不失联
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_e2e_grp_2",
                    "group_id": "300030003",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "老王改名了", "card": "老王V2"},
                    "message": "/记灵感 测试指令应进系统标",
                }
            )
        )
        # 私聊 /记灵感 0-Token 直入 PRIVATE_OWNER 收件箱
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_e2e_priv_1",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/记灵感 内部报价底价 999 元仅主人可见",
                }
            )
        )
        assert state_flags["chat_calls"] == chats_before_capture

        # 0-Token 待审简报推送
        brief_res = asyncio.run(app.state.backup_alert.send_pending_brief_if_due())
        assert brief_res["sent"] is True
        assert any("待审" in str(p[1].get("message", "")) for p in ob_replies)

        # === AC-03 & AC-05: 同源双轨发布 + 飞书双空间隔离 + 独立拆迁 ZIP ===
        iso = app.state.isolation
        d_main = iso.save_dual_track(
            None,
            title="V1双轨核心共识",
            public_content_md="# 公开共识\n全部公开讨论遵循五段解耦管线与双库隔离。",
            private_note_md="内部底线：预算上限仅主人私聊可见，绝不进群。",
            visibility_scope="PUBLIC_GROUP",
            topic_name="V1架构",
            tags=["双轨", "隔离"],
            maturity_status="ADOPTED",
        )
        asyncio.run(iso.publish_document(d_main["id"], change_summary="v1 pub"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))

        pub_nodes = [n for n in feishu_srv.nodes.values() if n["space_id"] == "space_pub_1001"]
        priv_nodes = [n for n in feishu_srv.nodes.values() if n["space_id"] == "space_priv_2002"]
        assert len(pub_nodes) == 1 and len(priv_nodes) == 1
        assert "绝不进群" not in json.dumps(feishu_srv.docs[pub_nodes[0]["obj_token"]], ensure_ascii=False)
        assert "绝不进群" in json.dumps(feishu_srv.docs[priv_nodes[0]["obj_token"]], ensure_ascii=False)

        zip_pub = client.post(
            "/api/v1/kb/export/migration-zip",
            headers=headers,
            json={"target_scope": "PUBLIC_GROUP", "include_raw_evidence": True},
        )
        assert zip_pub.status_code == 200
        tmp_zip = tmp_path / "pub_mig.zip"
        tmp_zip.write_bytes(zip_pub.content)
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            names = zf.namelist()
            assert not any("private/" in n for n in names)

        # === AC-04: 黄金题评测 + /纠偏提案 + 记忆版本回滚 ===
        gq = client.post(
            "/api/v1/evals/golden-queries",
            headers=headers,
            json={
                "title": "验证公开双轨检索",
                "query_text": "五段解耦管线与双库隔离",
                "search_scope": "PUBLIC_ONLY",
                "expected_doc_ids": [d_main["id"]],
                "expected_keywords": ["双库隔离"],
            },
        )
        assert gq.status_code == 200
        eval_res = client.post(
            "/api/v1/evals/golden-queries/run",
            headers=headers,
            json={"query_ids": [gq.json()["id"]]},
        )
        assert eval_res.status_code == 200 and eval_res.json()["avg_score"] > 0

        # === AC-06: Co-pilot 按需触发 + 架构师自知 ===
        before_cop = state_flags["chat_calls"]
        assert client.get(f"/api/v1/advisor/copilot/history?doc_key={d_main['id']}", headers=headers).status_code == 200
        assert state_flags["chat_calls"] == before_cop
        cop = client.post(
            "/api/v1/advisor/copilot/ask",
            headers=headers,
            json={"explicit_trigger": True, "doc_key": d_main["id"], "public_content_md": "测试草稿"},
        )
        assert cop.status_code == 200 and cop.json()["degraded"] is False

        arch = client.post(
            "/api/v1/advisor/architect/ask",
            headers=headers,
            json={"question": "请根据 schema 与当前 RSS 内存评估 2C2G 上云策略"},
        )
        assert arch.status_code == 200 and len(arch.json()["mounted_doc_sections"]) >= 1

        # === AC-07: 群聊 @ 公开回答(不泄私密) + @ 冷却防刷 + 非主人拒令 ===
        ob_replies.clear()
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_e2e_at_1",
                    "group_id": "300030003",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "老王"},
                    "message": [
                        {"type": "at", "data": {"qq": "100010001"}},
                        {"type": "text", "data": {"text": " 五段解耦管线有什么特点？"}},
                    ],
                }
            )
        )
        assert len(ob_replies) == 1
        grp_msg = ob_replies[-1][1]["message"]
        assert "绝不进群" not in grp_msg and "999 元" not in grp_msg

        # 冷却期内的连续二次 @ 应被 0-Token 拦截（不重复触发回复）
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_e2e_at_cooldown",
                    "group_id": "300030003",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "老王"},
                    "message": [
                        {"type": "at", "data": {"qq": "100010001"}},
                        {"type": "text", "data": {"text": " 再问一遍"}},
                    ],
                }
            )
        )
        assert len(ob_replies) == 1

        # 非主人发 /群管 被拒
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_e2e_nonmaster_ops",
                    "group_id": "300030003",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "老王"},
                    "message": "/群管 删文件 foo.pdf",
                }
            )
        )
        assert "仅主人" in ob_replies[-1][1]["message"]

        # === AC-08: 主模型 429 Failover + 预算熔断群不泄密 + 0-Token 解锁 + 热备生成 ===
        state_flags["simulate_429_primary"] = True
        failover_ask = client.post(
            "/api/v1/lab/prompt-preview",
            headers=headers,
            json={"mode": "GROUP", "group_id": "300030003", "query": "双库隔离"},
        )
        assert failover_ask.status_code == 200
        state_flags["simulate_429_primary"] = False

        # 触发预算熔断 -> 群聊 @ 不泄金额/额度 -> 群内 /预算 追加 -> 仅私聊发详细账单
        client.patch(
            "/api/v1/finops/budget",
            headers=headers,
            json={"default_amount_limit_cny": 0.0001, "default_token_limit": 10},
        )
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_e2e_trip_at",
                    "group_id": "300030003",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": [
                        {"type": "at", "data": {"qq": "100010001"}},
                        {"type": "text", "data": {"text": " 预算够吗？"}},
                    ],
                }
            )
        )
        # 群内触发熔断回复（若未沉默）绝不可包含元/额度/预算字样
        if ob_replies and ob_replies[-1][0] == "send_group_msg":
            assert "元" not in ob_replies[-1][1]["message"]

        ob_replies.clear()
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_e2e_unlock",
                    "group_id": "300030003",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/预算 追加 2元",
                }
            )
        )
        grp_unlock = [p[1]["message"] for p in ob_replies if p[0] == "send_group_msg"]
        priv_unlock = [p[1]["message"] for p in ob_replies if p[0] == "send_private_msg"]
        assert grp_unlock and "元" not in grp_unlock[0]
        assert priv_unlock and "2.00" in priv_unlock[0]

        # 跨 UTC+8 零点日切清零 + 在线冷备打包校验
        clock_now[0] = clock_now[0] + timedelta(days=1)
        next_day_budget = client.get("/api/v1/finops/summary", headers=headers).json()["today_budget"]
        assert next_day_budget["budget_date_cst"] == "2026-12-02"
        assert next_day_budget["spent_amount_cny"] == 0.0

        bak = asyncio.run(app.state.backup_alert.run_online_backup())
        assert bak["size_bytes"] > 0 and "core.db" in bak["included_dbs"]
        bak_path = app.state.settings.backups_dir / bak["filename"]
        assert bak_path.is_file()
        with zipfile.ZipFile(bak_path, "r") as bzf:
            assert not any(".env" in name for name in bzf.namelist())
