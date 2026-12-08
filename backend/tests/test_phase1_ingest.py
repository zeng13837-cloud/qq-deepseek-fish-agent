"""Phase 1 自动化验收测试：OneBot 适配、0-Token 录制、防裂图去重、补拉、备份与零 LLM 校验。"""

from __future__ import annotations

import ast
import json
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.main import create_app


def _make_phase1_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase1Password!2026",
        "jwt_secret_key": "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase1-ws-secret-token",
        "max_attachment_mb": 1,
        "backup_retain_count": 3,
        "onebot_rate_limit_min_interval_ms": 0,
        "backfill_gap_warn_minutes": 10,
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase1Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_group_ingest_mixed_media_cards_dedup_oversize_recall_and_identity(
    tmp_path: Path,
) -> None:
    """验证图文混排原子存储、JSON 卡片解包、流式防裂图/超限跳过/SHA256 去重、撤回与身份锚定。"""
    img_bytes = b"\x89PNG\r\n\x1a\nMOCK_PNG_CONTENT_1234567890"
    huge_bytes = b"X" * (1024 * 1024 + 512)  # 超过测试设置的 1MB 限制

    def mock_handler(request: httpx.Request) -> httpx.Response:
        if "huge.bin" in str(request.url):
            return httpx.Response(200, content=huge_bytes)
        if "img1.png" in str(request.url) or "img_dup.png" in str(request.url):
            return httpx.Response(200, content=img_bytes)
        return httpx.Response(404)

    transport = httpx.MockTransport(mock_handler)
    settings = _make_phase1_settings(tmp_path)
    app = create_app(settings, http_client_factory=lambda: httpx.AsyncClient(transport=transport))

    with TestClient(app) as client:
        ingest = app.state.ingest

        # 1. 发送图文混排 + JSON 分享卡片
        json_card = json.dumps(
            {
                "app": "com.tencent.structmsg",
                "meta": {
                    "news": {
                        "tag": "公众号文章",
                        "title": "大肥鱼RAG架构实践",
                        "desc": "双库物理隔离最佳实践",
                        "jumpUrl": "https://mp.weixin.qq.com/s/abc?utm_source=qq&from=groupmessage",
                    }
                },
            },
            ensure_ascii=False,
        )
        res1 = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 1001,
                "group_id": 300030003,
                "user_id": 555666,
                "time": 1764100000,
                "sender": {"nickname": "旧昵称张三", "card": "群名片张三"},
                "message": [
                    {"type": "text", "data": {"text": "看下这个想法："}},
                    {"type": "image", "data": {"file": "a.png", "url": "https://cdn.example/img1.png"}},
                    {"type": "json", "data": {"data": json_card}},
                ],
            }
        )
        assert res1["accepted"] is True
        assert res1["attachment_count"] == 2

        # 2. 相同群友改名片并发送内容完全相同的新图片 URL + 一个超限大文件
        res2 = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 1002,
                "group_id": 300030003,
                "user_id": 555666,
                "time": 1764100060,
                "sender": {"nickname": "新昵称老三", "card": "老三v2"},
                "message": [
                    {"type": "image", "data": {"file": "b.png", "url": "https://cdn.example/img_dup.png"}},
                    {"type": "file", "data": {"name": "huge.bin", "url": "https://cdn.example/huge.bin", "size": 500}},
                ],
            }
        )
        assert res2["accepted"] is True
        await ingest.drain_background_tasks()

        # 3. 发送系统指令与纯水话降噪消息、撤回事件、以及非目标群消息
        cmd_res = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 1003,
                "group_id": 300030003,
                "user_id": 200020002,
                "time": 1764100120,
                "sender": {"nickname": "主人"},
                "message": [{"type": "text", "data": {"text": "/预算 追加 2元"}}],
            }
        )
        assert cmd_res["is_system_command"] is True

        noise_res = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 1004,
                "group_id": 300030003,
                "user_id": 555666,
                "time": 1764100180,
                "sender": {"nickname": "新昵称老三"},
                "message": [{"type": "text", "data": {"text": "+1"}}],
            }
        )
        assert noise_res["is_local_noise"] is True

        other_group_res = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 9999,
                "group_id": 999999999,
                "user_id": 555666,
                "time": 1764100200,
                "message": [{"type": "text", "data": {"text": "无关群消息"}}],
            }
        )
        assert other_group_res["accepted"] is False

        recall_res = await ingest.handle_onebot_event(
            {
                "post_type": "notice",
                "notice_type": "group_recall",
                "group_id": 300030003,
                "message_id": 1002,
            }
        )
        assert recall_res["updated_rows"] == 1

        # 4. 校验落库与去重状态
        with app.state.core_db.session() as session:
            ident = session.execute(
                text("SELECT latest_nickname, nickname_history_json FROM member_identities WHERE qq_user_id='555666'")
            ).mappings().one()
            assert ident["latest_nickname"] == "新昵称老三"
            assert json.loads(ident["nickname_history_json"]) == ["旧昵称张三", "新昵称老三"]

            imgs = session.execute(
                text(
                    "SELECT download_status, sha256_hash, local_rel_path FROM raw_attachments "
                    "WHERE attachment_type = 'IMAGE' ORDER BY created_at"
                )
            ).mappings().all()
            assert len(imgs) == 2
            assert imgs[0]["download_status"] == "DOWNLOADED"
            assert imgs[1]["download_status"] == "DOWNLOADED"
            assert imgs[0]["sha256_hash"] == imgs[1]["sha256_hash"]
            assert imgs[0]["local_rel_path"] == imgs[1]["local_rel_path"]

            huge_att = session.execute(
                text("SELECT download_status, local_rel_path FROM raw_attachments WHERE original_filename='huge.bin'")
            ).mappings().one()
            assert huge_att["download_status"] == "SKIPPED_TOO_LARGE"
            assert huge_att["local_rel_path"] is None

            card_att = session.execute(
                text("SELECT normalized_url, extracted_text_md FROM raw_attachments WHERE attachment_type='JSON_CARD'")
            ).mappings().one()
            assert card_att["normalized_url"] == "https://mp.weixin.qq.com/s/abc"
            assert "大肥鱼RAG架构实践" in card_att["extracted_text_md"]

            recalled_row = session.execute(
                text("SELECT is_recalled FROM raw_messages WHERE onebot_message_id='1002'")
            ).scalar_one()
            assert recalled_row == 1

        # 5. 验证 API 列表默认隐藏水话、可选含水话与撤回状态
        headers = _login_headers(client)
        msgs_resp = client.get("/api/v1/ingest/messages", headers=headers)
        assert msgs_resp.status_code == 200
        returned_ids = {item["onebot_message_id"] for item in msgs_resp.json()["items"]}
        assert "1004" not in returned_ids
        assert "1001" in returned_ids


def test_onebot_ws_auth_backfill_dedup_and_scan_group_files(tmp_path: Path) -> None:
    """验证反向 WS 令牌鉴权、连接自动断点补拉去重、权限检测与 0-Token 存量群文件扫描。"""
    settings = _make_phase1_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        # 1. 先预先写入一条消息 2001，模拟断点补拉时发生重叠
        app.state.ingest.ingest_message_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 2001,
                "group_id": 300030003,
                "user_id": 777888,
                "time": 1764101000,
                "sender": {"nickname": "老王"},
                "message": [{"type": "text", "data": {"text": "已录制消息2001"}}],
            },
            schedule_downloads=False,
        )

        # 2. 错误 Token 拒绝连接
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/ws/onebot?access_token=wrong-token"),
        ):
            pass

        headers = _login_headers(client)

        # 3. 正确 Token 接入并模拟 NapCatQQ 响应 RPC API
        with client.websocket_connect("/ws/onebot?access_token=phase1-ws-secret-token") as ws:
            def _mock_napcat_responder() -> None:
                for _ in range(6):
                    try:
                        raw = ws.receive_text()
                    except (WebSocketDisconnect, anyio.ClosedResourceError, RuntimeError, OSError):
                        break
                    req = json.loads(raw)
                    action = req.get("action")
                    echo = req.get("echo")
                    if action == "get_group_member_info":
                        ws.send_text(json.dumps({"status": "ok", "retcode": 0, "echo": echo, "data": {"role": "admin"}}))
                    elif action == "get_group_msg_history":
                        ws.send_text(
                            json.dumps(
                                {
                                    "status": "ok",
                                    "retcode": 0,
                                    "echo": echo,
                                    "data": {
                                        "messages": [
                                            {
                                                "message_id": 2001,
                                                "user_id": 777888,
                                                "time": 1764101000,
                                                "sender": {"nickname": "老王"},
                                                "message": [{"type": "text", "data": {"text": "已录制消息2001"}}],
                                            },
                                            {
                                                "message_id": 2002,
                                                "user_id": 777888,
                                                "time": 1764101050,
                                                "sender": {"nickname": "老王"},
                                                "message": [{"type": "text", "data": {"text": "停机漏掉的新灵感2002"}}],
                                            },
                                        ]
                                    },
                                }
                            )
                        )
                    elif action == "get_group_root_files":
                        ws.send_text(
                            json.dumps(
                                {
                                    "status": "ok",
                                    "retcode": 0,
                                    "echo": echo,
                                    "data": {
                                        "files": [{"file_id": "f1", "file_name": "产品白皮书.pdf", "file_size": 204800}],
                                        "folders": [{"folder_id": "dir1", "folder_name": "历史会议"}],
                                    },
                                }
                            )
                        )
                    elif action == "get_group_files_by_folder":
                        ws.send_text(
                            json.dumps(
                                {
                                    "status": "ok",
                                    "retcode": 0,
                                    "echo": echo,
                                    "data": {
                                        "files": [{"file_id": "f2", "file_name": "周会纪要.md", "file_size": 4096}],
                                        "folders": [],
                                    },
                                }
                            )
                        )

            responder = threading.Thread(target=_mock_napcat_responder, daemon=True)
            responder.start()

            # 等待连接自动触发的断点补拉完成
            deadline = time.time() + 5.0
            while time.time() < deadline:
                st = client.get("/api/v1/ingest/status", headers=headers).json()
                if st["backfill"]["last_result"] == "COMPLETED":
                    break
                time.sleep(0.05)

            status_data = client.get("/api/v1/ingest/status", headers=headers).json()
            assert status_data["group_profile"]["bot_group_role"] == "ADMIN"
            assert status_data["backfill"]["inserted_count"] == 1
            assert status_data["backfill"]["duplicate_count"] == 1

            # 触发存量群文件 0-Token 扫描
            scan_resp = client.post("/api/v1/ingest/scan-group-files", headers=headers)
            assert scan_resp.status_code == 200
            assert scan_resp.json()["added"] == 2
            assert scan_resp.json()["folders_visited"] == 1

            # 再次扫描幂等去重
            scan_resp2 = client.post("/api/v1/ingest/scan-group-files", headers=headers)
            assert scan_resp2.status_code == 200
            assert scan_resp2.json()["added"] == 0

            # 校验数据库内无重复 2001 且 2002 已补齐
            with app.state.core_db.session() as session:
                cnt_2001 = session.execute(
                    text("SELECT COUNT(*) FROM raw_messages WHERE onebot_message_id='2001'")
                ).scalar_one()
                cnt_2002 = session.execute(
                    text("SELECT COUNT(*) FROM raw_messages WHERE onebot_message_id='2002'")
                ).scalar_one()
                assert cnt_2001 == 1
                assert cnt_2002 == 1


async def test_private_flash_note_web_upload_and_backfill_gap_warning(tmp_path: Path) -> None:
    """验证主人私聊 /记灵感 隔离、Web 新建/上传去重与超限拦截、及历史补拉缺口告警。"""
    settings = _make_phase1_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        ingest = app.state.ingest
        headers = _login_headers(client)

        # 1. 非主人私聊被拒，主人非 /记灵感 私聊不混入待审，主人 /记灵感 入 PRIVATE_OWNER
        r_stranger = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "message_id": 3001,
                "user_id": 999999,
                "message": [{"type": "text", "data": {"text": "/记灵感 冒充主人"}}],
            }
        )
        assert r_stranger["accepted"] is False

        r_chat = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "message_id": 3002,
                "user_id": 200020002,
                "message": [{"type": "text", "data": {"text": "/预算 查询"}}],
            }
        )
        assert r_chat["accepted"] is False

        r_flash = await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "message_id": 3003,
                "user_id": 200020002,
                "message": [{"type": "text", "data": {"text": "/记灵感 深夜闪念：做个黄金题集回归"}}],
            }
        )
        assert r_flash["accepted"] is True
        assert r_flash["visibility_scope"] == "PRIVATE_OWNER"

        # 2. Web 新建笔记 + 文件上传 + 重复上传去重 + 超限 413 拒绝
        note_resp = client.post(
            "/api/v1/ingest/notes",
            headers=headers,
            json={"title": "历史会议笔记", "content": "参考 https://example.com/doc", "visibility_scope": "PRIVATE_OWNER"},
        )
        assert note_resp.status_code == 200

        up1 = client.post(
            "/api/v1/ingest/upload",
            headers=headers,
            files={"file": ("notes.md", b"# Hello Dafeiyu\nContent", "text/markdown")},
            data={"visibility_scope": "PUBLIC_GROUP", "note": "历史文档补录"},
        )
        assert up1.status_code == 200
        assert up1.json()["deduplicated"] is False

        up2 = client.post(
            "/api/v1/ingest/upload",
            headers=headers,
            files={"file": ("notes_copy.md", b"# Hello Dafeiyu\nContent", "text/markdown")},
            data={"visibility_scope": "PUBLIC_GROUP"},
        )
        assert up2.status_code == 200
        assert up2.json()["deduplicated"] is True
        assert up2.json()["local_rel_path"] == up1.json()["local_rel_path"]

        up_huge = client.post(
            "/api/v1/ingest/upload",
            headers=headers,
            files={"file": ("too_big.bin", b"A" * (1024 * 1024 + 100), "application/octet-stream")},
        )
        assert up_huge.status_code == 413

        # 3. 模拟离线超过 1 小时但历史补拉返回空 -> 触发缺口警告
        with app.state.core_db.session() as session:
            session.execute(
                text("UPDATE group_profiles SET last_backfill_time = :old_ts"),
                {"old_ts": int(time.time()) - 3600},
            )
        app.state.onebot.connected = True

        async def _empty_history(*args, **kwargs):
            return []

        async def _dummy_role(*args, **kwargs):
            return {"role": "admin"}

        app.state.onebot.get_group_msg_history = _empty_history
        app.state.onebot.get_group_member_info = _dummy_role

        bf_res = await ingest.run_backfill()
        assert bf_res["gap_warning"] is True
        assert "缺口" in bf_res["gap_warning_message"]


def test_online_backup_excludes_secrets_and_verifies_sqlite_integrity(tmp_path: Path) -> None:
    """验证 SQLite 在线热备打包完整性、严禁包含 .env 密钥文件及安全下载接口。"""
    settings = _make_phase1_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 在 markdown_vault 下故意放置一个伪造 .env 文件与正常 md，校验备份自动剔除 .env
        pub_vault = settings.markdown_vault_dir / "public"
        pub_vault.mkdir(parents=True, exist_ok=True)
        (pub_vault / "idea.md").write_text("# 公开灵感", encoding="utf-8")
        (pub_vault / ".env.leak").write_text("SECRET=should_never_be_backed_up", encoding="utf-8")

        resp = client.post("/api/v1/system/backups", headers=headers)
        assert resp.status_code == 200
        backup_info = resp.json()
        assert set(backup_info["included_dbs"]) == {
            "core.db",
            "kb_public_vec.db",
            "kb_private_vec.db",
        }

        zip_name = backup_info["filename"]
        dl = client.get(f"/api/v1/system/backups/{zip_name}", headers=headers)
        assert dl.status_code == 200

        zip_path = settings.backups_dir / zip_name
        extract_dir = tmp_path / "verify_extract"
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            assert "db/core.db" in names
            assert "db/kb_public_vec.db" in names
            assert "db/kb_private_vec.db" in names
            assert "markdown_vault/public/idea.md" in names
            assert all(".env" not in n for n in names)
            zf.extractall(extract_dir)

        conn = sqlite3.connect(extract_dir / "db" / "core.db")
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        conn.close()
        assert integrity == "ok"

        # 路径穿越防护
        bad_dl = client.get("/api/v1/system/backups/..secret.zip", headers=headers)
        assert bad_dl.status_code == 404


async def test_disconnect_alert_and_zero_token_pending_brief(tmp_path: Path) -> None:
    """验证掉线飞书 Webhook 告警与 0-Token 待审简报推送。"""
    sent_webhooks: list[dict] = []
    sent_private: list[tuple[str, str]] = []

    def mock_webhook(request: httpx.Request) -> httpx.Response:
        sent_webhooks.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0})

    settings = _make_phase1_settings(
        tmp_path,
        alert_feishu_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/mock",
    )
    app = create_app(settings)

    with TestClient(app):
        backup_alert = app.state.backup_alert
        ingest = app.state.ingest
        onebot = app.state.onebot

        # 测试 Webhook 告警（直接验证离线状态告警路径）
        orig_async_client = httpx.AsyncClient

        def _patched_client(*args, **kwargs):
            kwargs.pop("proxy", None)
            return orig_async_client(transport=httpx.MockTransport(mock_webhook), **kwargs)

        import app.services.backup_alert as ba_mod

        old_cls = ba_mod.httpx.AsyncClient
        ba_mod.httpx.AsyncClient = _patched_client  # type: ignore[misc]
        try:
            alert_res = await backup_alert.send_disconnect_alert("测试掉线")
            assert alert_res["sent"] is True
            assert "feishu_webhook" in alert_res["channels"]
            assert "测试掉线" in sent_webhooks[0]["content"]["text"]
        finally:
            ba_mod.httpx.AsyncClient = old_cls  # type: ignore[misc]

        # 写入 1 条待审消息后验证 0-Token 简报统计与推送
        ingest.create_manual_note("待审标题", "待审内容", "PRIVATE_OWNER")
        onebot.connected = True

        async def _mock_send_private(user_id: str, message: str) -> dict:
            sent_private.append((user_id, message))
            return {"message_id": 1}

        onebot.send_private_msg = _mock_send_private  # type: ignore[method-assign]
        brief_res = await backup_alert.send_pending_brief_if_due()
        assert brief_res["sent"] is True
        assert brief_res["stats"]["unprocessed_messages"] == 1
        assert len(sent_private) == 1
        assert "1 条待审消息" in sent_private[0][1]


def test_code_law_2_zero_llm_imports_in_phase1_modules() -> None:
    """代码铁律 #2 静态 AST 审计：0-Token 模块绝不允许 import 任何 LLM SDK。"""
    backend_app = Path(__file__).resolve().parents[1] / "app"
    zero_token_files = [
        backend_app / "adapters" / "onebot_v11.py",
        backend_app / "pipeline" / "card_unpacker.py",
        backend_app / "pipeline" / "noise_filter.py",
        backend_app / "services" / "ingest.py",
        backend_app / "services" / "backup_alert.py",
    ]
    forbidden_roots = {"openai", "anthropic", "google", "litellm", "langchain", "llama_index"}

    for file_path in zero_token_files:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.split(".")[0]
                    assert root_pkg not in forbidden_roots, f"{file_path} 违规导入 {root_pkg}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_pkg = node.module.split(".")[0]
                assert root_pkg not in forbidden_roots, f"{file_path} 违规导入 {root_pkg}"
