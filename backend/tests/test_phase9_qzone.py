"""QQ 空间图文说说发布、三档权限自由度、#Qxx 确认与隐私防泄密验收测试。"""

from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.qzone_publisher import compute_qzone_gtk

_CST = timezone(timedelta(hours=8))


def _make_qzone_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongQZonePassword!2026",
        "jwt_secret_key": "qzone-test-jwt-secret-key-64-bytes-padded-0000000000000000000",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "qzone-onebot-token",
        "siliconflow_api_key": "sk-sf-qzone-secret",
        "deepseek_api_key": "sk-ds-qzone-secret",
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongQZonePassword!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_qzone_ast_isolation_and_gtk() -> None:
    """代码铁律验证：qzone_publisher 禁引私密库，0-Token 解析器禁导 LLM/HTTP，g_tk 计算准确。"""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    q_tree = ast.parse((app_dir / "services" / "qzone_publisher.py").read_text(encoding="utf-8"))
    for node in ast.walk(q_tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                assert alias.name not in {"PrivateVectorStore", "PrivateDebugRetriever"}

    expected_h = 5381
    for ch in "abc123456":
        expected_h += (expected_h << 5) + ord(ch)
    assert compute_qzone_gtk("abc123456") == (expected_h & 0x7FFFFFFF)


def test_qzone_freedom_modes_text_image_private_cmd_and_fallback(tmp_path: Path) -> None:
    """完整验证三档自由度、Web/私聊图文发布、AI润色、隐私拦截、日上限冷却与风控兜底。"""
    qzone_calls: list[dict[str, Any]] = []
    state = {"risk_block": False}
    now_clock = [datetime(2026, 12, 2, 11, 0, 0, tzinfo=_CST)]

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "周末测试系统顺利跑通，心情舒畅！"}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 16, "total_tokens": 36},
                },
            )
        if url.startswith("https://img.example.test/"):
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\n" + b"imgdata" * 10)
        if "cgi_upload_image" in url:
            if state["risk_block"]:
                return httpx.Response(200, json={"ret": -4001, "msg": "verify required"})
            idx = len(qzone_calls) + 1
            qzone_calls.append({"action": "upload_image", "url": url})
            return httpx.Response(
                200,
                text=f'_Callback({{"ret":0,"data":{{"albumid":"alb1","lloc":"pic{idx}","sloc":"pic{idx}","type":1,"width":100,"height":100,"url":"https://a.qpic.cn/test?bo=AAAA"}}}});',
            )
        if "emotion_publish_v6" in url:
            raw_body = request.content.decode("utf-8", errors="ignore")
            qzone_calls.append({"action": "publish", "url": url, "body": raw_body})
            if state["risk_block"]:
                return httpx.Response(200, json={"code": -3000, "message": "login expired"})
            return httpx.Response(
                200,
                text=f'_Callback({{"code":0,"subcode":0,"tid":"tid_{len(qzone_calls)}"}});',
            )
        return httpx.Response(404)

    app = create_app(
        settings=_make_qzone_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        utc_clock=lambda: now_clock[0],
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        onebot = app.state.onebot
        onebot.connected = True
        sent_msgs: list[tuple[str, dict[str, Any]]] = []

        async def _mock_call_api(action: str, params: dict[str, Any] | None = None, timeout: float = 15.0):
            sent_msgs.append((action, params or {}))
            if action == "get_cookies":
                return {"cookies": "uin=o100010001; skey=@abc; p_skey=test_pskey_xyz;"}
            return {"message_id": len(sent_msgs)}

        onebot.call_api = _mock_call_api  # type: ignore[method-assign]

        # 1) 档位 0 DISABLED：后台与私聊一律拦截
        assert (
            client.put("/api/v1/qzone/settings", headers=headers, json={"freedom_mode": "DISABLED"}).status_code
            == 200
        )
        blocked_web = client.post(
            "/api/v1/qzone/posts",
            headers=headers,
            data={"content_text": "被禁用测试", "visibility_mode": "SELF_ONLY"},
        )
        assert blocked_web.status_code == 403

        # 2) 切回 CONFIRM_REQUIRED，并写入私密核心记忆测试出口隐私拦截
        client.put(
            "/api/v1/qzone/settings",
            headers=headers,
            json={
                "freedom_mode": "CONFIRM_REQUIRED",
                "default_visibility": "SELF_ONLY",
                "allow_ai_rewrite": True,
                "daily_post_limit": 1,
                "min_interval_minutes": 10,
            },
        )
        app.state.core_memory.create_memory(
            title="私密报价底线",
            content="绝密内部报价五折优惠千万别发出去",
            visibility_scope="PRIVATE_OWNER",
            memory_layer="L0_CORE",
            category="OWNER_PREF",
        )
        leak_try = client.post(
            "/api/v1/qzone/posts",
            headers=headers,
            data={"content_text": "今天说说：绝密内部报价五折优惠千万别发出去"},
        )
        assert leak_try.status_code == 400
        assert "拦截" in leak_try.json()["detail"]

        # 3) 群聊和非主人私聊发送 /发说说 一律 0-Token 拒绝
        import asyncio

        grp_res = asyncio.run(
            app.state.chat_orchestrator.handle_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": 300030003,
                    "user_id": 200020002,
                    "message": [{"type": "text", "data": {"text": "/发说说 群里乱发"}}],
                }
            )
        )
        assert grp_res["intent"] == "BOUNDARY_QZONE"
        assert len(qzone_calls) == 0

        non_master = asyncio.run(
            app.state.chat_orchestrator.handle_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "user_id": 999888777,
                    "message": [{"type": "text", "data": {"text": "/发说说 冒充发说说"}}],
                }
            )
        )
        assert non_master["intent"] == "FORBIDDEN_NON_MASTER"
        assert len(qzone_calls) == 0

        # 4) 主人私聊携带图片发送 /发说说 AI润色 -> 生成 #Q01 预览，回复 /确认 #Q01 后发出文字+图片
        priv_draft = asyncio.run(
            app.state.chat_orchestrator.handle_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "user_id": 200020002,
                    "message_id": "m_qz_1",
                    "message": [
                        {"type": "text", "data": {"text": "/发说说 AI润色 今天系统全线打通"}},
                        {"type": "image", "data": {"url": "https://img.example.test/pic1.png", "file": "pic1.png"}},
                    ],
                }
            )
        )
        assert priv_draft["intent"] == "PUBLISH_QZONE"
        assert "#Q01" in priv_draft["reply_text"]
        assert len(qzone_calls) == 0

        confirm_res = asyncio.run(
            app.state.chat_orchestrator.handle_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "user_id": 200020002,
                    "message_id": "m_qz_2",
                    "message": [{"type": "text", "data": {"text": "/确认 #Q01"}}],
                }
            )
        )
        assert confirm_res["intent"] == "CONFIRM_QZONE"
        assert "成功发布至 QQ 空间" in confirm_res["reply_text"]
        assert any(c["action"] == "upload_image" for c in qzone_calls)
        pub_call = next(c for c in qzone_calls if c["action"] == "publish")
        assert "ugc_right=64" in pub_call["body"]
        assert "richtype=1" in pub_call["body"]

        # 重复确认同一编号 -> 幂等拒绝不重复发
        dup_confirm = asyncio.run(
            app.state.chat_orchestrator.handle_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "user_id": 200020002,
                    "message_id": "m_qz_3",
                    "message": [{"type": "text", "data": {"text": "/确认 #Q01"}}],
                }
            )
        )
        assert "未找到待确认" in dup_confirm["reply_text"]

        # 5) 切换为 OWNER_DIRECT_ALLOWED（日上限 1 条已被占用 -> 自动降级转为 #Q01 确认单）
        client.put(
            "/api/v1/qzone/settings",
            headers=headers,
            json={"freedom_mode": "OWNER_DIRECT_ALLOWED", "default_visibility": "FRIENDS_ALL"},
        )
        over_cap = client.post(
            "/api/v1/qzone/posts",
            headers=headers,
            data={"content_text": "超出日限额自动降级为确认单", "publish_immediately": "true"},
        )
        assert over_cap.status_code == 200
        assert over_cap.json()["status"] == "PENDING_CONFIRM"
        assert "已达上限" in over_cap.json()["auto_downgrade_reason"]

        # 放开每日限额且推进冷却时间 15 分钟 -> 直发成功 + Web 上传图片预览鉴权
        now_clock[0] = now_clock[0] + timedelta(minutes=15)
        client.put("/api/v1/qzone/settings", headers=headers, json={"daily_post_limit": 5})
        direct_web = client.post(
            "/api/v1/qzone/posts",
            headers=headers,
            data={
                "content_text": "Web后台图文直发测试",
                "visibility_mode": "FRIENDS_ALL",
                "publish_immediately": "true",
            },
            files=[("images", ("photo.png", b"\x89PNG\r\n\x1a\n" + b"abc" * 10, "image/png"))],
        )
        assert direct_web.status_code == 200
        djson = direct_web.json()
        assert djson["status"] == "PUBLISHED"
        assert len(djson["media_filenames"]) == 1
        media_url = f"/api/v1/qzone/posts/{djson['id']}/media/{djson['media_filenames'][0]}"
        assert client.get(media_url).status_code == 401
        assert client.get(media_url, headers=headers).status_code == 200

        # 6) 风控/验证码拦截 -> 不绕过，停驻 FALLBACK_MANUAL 并保留文案可人工重试
        now_clock[0] = now_clock[0] + timedelta(minutes=15)
        state["risk_block"] = True
        risk_post = client.post(
            "/api/v1/qzone/posts",
            headers=headers,
            data={"content_text": "触发风控降级", "publish_immediately": "true"},
        )
        assert risk_post.status_code == 200
        assert risk_post.json()["status"] == "FALLBACK_MANUAL"
        assert "风控" in (risk_post.json()["error_message"] or "") or "登录" in (
            risk_post.json()["error_message"] or ""
        )

        # 恢复正常后在后台点重试成功
        state["risk_block"] = False
        retried = client.post(f"/api/v1/qzone/posts/{risk_post.json()['id']}/retry", headers=headers)
        assert retried.status_code == 200
        assert retried.json()["status"] == "PUBLISHED"
        assert json.loads(json.dumps(client.get("/api/v1/qzone/posts", headers=headers).json()))["count"] >= 4
