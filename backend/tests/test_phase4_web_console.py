"""Phase 4 自动化验收测试：SPA 托管隔离、一键自检、黄金题回归、L0 记忆红线与预览安全。"""

from __future__ import annotations

import ast
import asyncio
import json
import time
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.db.init_db import seed_default_v1_context
from app.main import create_app


def _make_phase4_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase4Password!2026",
        "jwt_secret_key": "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase4-ws-token",
        "siliconflow_api_key": "sk-sf-secret-phase4-9988",
        "zhipu_api_key": "zp-secret-phase4-7766",
        "deepseek_api_key": "sk-ds-secret-phase4-5544",
        "backup_llm_api_key": "sk-bk-secret-phase4-3322",
        "alert_feishu_webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/super-secret-hook",
        "alert_smtp_password": "smtp-secret-password-999",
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
        json={"username": "admin", "password": "StrongPhase4Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _deterministic_vec(text_val: str, dim: int = 8) -> list[float]:
    vec = [0.05] * dim
    if any(k in text_val for k in ("开源硬件", "硬件", "PCB")):
        vec[0] = 0.95
        vec[1] = 0.25
    if any(k in text_val for k in ("私密底价", "供应商", "机密")):
        vec[2] = 0.95
        vec[3] = 0.30
    return vec


def _make_mock_ai_transport(counter: dict[str, int] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if counter is not None:
            counter["calls"] = counter.get("calls", 0) + 1
        if url.endswith("/embeddings"):
            payload = json.loads(request.content.decode("utf-8"))
            inputs = payload["input"]
            if isinstance(inputs, str):
                inputs = [inputs]
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model", "BAAI/bge-m3"),
                    "data": [
                        {"object": "embedding", "index": idx, "embedding": _deterministic_vec(t)}
                        for idx, t in enumerate(inputs)
                    ],
                    "usage": {"prompt_tokens": 16, "total_tokens": 16},
                },
            )
        return httpx.Response(404, json={"error": "not mocked"})

    return httpx.MockTransport(handler)


def test_spa_fallback_routing_and_api_json_404(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html><body>DAFEIYU_SPA</body></html>", encoding="utf-8")
    (assets_dir / "app-test.js").write_text("console.log('ok');", encoding="utf-8")

    settings = _make_phase4_settings(tmp_path)
    app = create_app(settings=settings, static_dir=static_dir)

    with TestClient(app) as client:
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert "DAFEIYU_SPA" in r_root.text

        r_deep = client.get("/kb/doc_123")
        assert r_deep.status_code == 200
        assert "DAFEIYU_SPA" in r_deep.text

        r_asset = client.get("/assets/app-test.js")
        assert r_asset.status_code == 200
        assert "console.log('ok')" in r_asset.text

        r_docs = client.get("/docs")
        assert r_docs.status_code == 200

        r_api_missing = client.get("/api/v1/not-exist")
        assert r_api_missing.status_code == 404
        assert r_api_missing.headers["content-type"].startswith("application/json")
        assert r_api_missing.json()["detail"] == "Not Found"

        r_api_prefix = client.get("/api")
        assert r_api_prefix.status_code == 404


def test_preflight_check_zero_secret_leak_and_warn_without_keys(tmp_path: Path) -> None:
    settings_full = _make_phase4_settings(tmp_path / "full")
    app_full = create_app(settings=settings_full)
    with TestClient(app_full) as client:
        assert client.post("/api/v1/system/preflight-check").status_code == 401
        headers = _login_headers(client)

        resp = client.post("/api/v1/system/preflight-check", headers=headers)
        assert resp.status_code == 200
        raw_text = resp.text
        for secret_val in (
            "sk-sf-secret-phase4-9988",
            "zp-secret-phase4-7766",
            "sk-ds-secret-phase4-5544",
            "sk-bk-secret-phase4-3322",
            "super-secret-hook",
            "smtp-secret-password-999",
            "phase4-ws-token",
        ):
            assert secret_val not in raw_text

        data = resp.json()
        keys = [c["key"] for c in data["checks"]]
        assert keys == [
            "napcat_ws",
            "group_admin_role",
            "backfill_readiness",
            "model_providers",
            "backup_and_alerts",
            "databases_and_vectors",
            "feishu_wiki",
        ]
        assert data["capabilities"]["web_kb_ready"] is True
        assert data["capabilities"]["ai_pipeline_ready"] is True
        assert data["capabilities"]["feishu_sync_ready"] is True

    # 遵循用户选项 A2：缺少模型 Key 时标黄 warn 且 ai_pipeline_ready=false，但不阻塞 0-Token
    settings_nokey = _make_phase4_settings(
        tmp_path / "nokey",
        siliconflow_api_key="",
        zhipu_api_key="",
        deepseek_api_key="",
        backup_llm_api_key="",
    )
    app_nokey = create_app(settings=settings_nokey)
    with TestClient(app_nokey) as client:
        headers = _login_headers(client)
        resp = client.post("/api/v1/system/preflight-check", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["capabilities"]["ai_pipeline_ready"] is False
        assert body["capabilities"]["web_kb_ready"] is True
        prov_check = next(c for c in body["checks"] if c["key"] == "model_providers")
        assert prov_check["status"] == "warn"
        assert prov_check["blocking"] is False


def test_core_memories_l0_800_limit_versions_rollback_and_idempotent_seed(tmp_path: Path) -> None:
    settings = _make_phase4_settings(tmp_path)
    app = create_app(settings=settings)

    with TestClient(app) as client:
        headers = _login_headers(client)
        # 重入 seed_default_v1_context 保持幂等且 L0 <= 800
        seed_default_v1_context(app.state.core_db, settings)

        r_list = client.get("/api/v1/memories", headers=headers)
        assert r_list.status_code == 200
        list_data = r_list.json()
        assert list_data["count"] == 5
        assert list_data["l0_budget"]["limit_tokens"] == 800
        assert 0 < list_data["l0_budget"]["used_tokens"] < 400

        # 超限新建 L0_CORE 必须被 HTTP 422 拦截，且数据库无脏写入
        giant_text = "超限记忆规则内容测试。" * 450
        r_over = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "title": "超限L0规则",
                "content": giant_text,
                "memory_layer": "L0_CORE",
                "category": "OWNER_PREF",
                "visibility_scope": "PUBLIC_GROUP",
                "is_enabled": True,
            },
        )
        assert r_over.status_code == 422
        assert r_over.json()["detail"]["code"] == "L0_TOKEN_LIMIT_EXCEEDED"
        assert client.get("/api/v1/memories", headers=headers).json()["count"] == 5

        # 正常新建一条禁用态 L0，再启用/编辑写入版本快照并回滚
        r_create = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "title": "回答风格补充",
                "content": "优先用要点列表输出，避免长段废话。",
                "memory_layer": "L0_CORE",
                "category": "OWNER_PREF",
                "visibility_scope": "PUBLIC_GROUP",
                "priority": 40,
                "is_enabled": True,
                "change_reason": "首次新增",
            },
        )
        assert r_create.status_code == 200
        mem_id = r_create.json()["item"]["id"]

        r_upd = client.put(
            f"/api/v1/memories/{mem_id}",
            headers=headers,
            json={
                "content": "第二版：先给结论再列 3 条依据。",
                "change_reason": "调整为结论前置",
            },
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["item"]["current_version"] == 2

        # 修改一条记录超限也必须被 422 拦住且保持 v2
        r_upd_over = client.put(
            f"/api/v1/memories/{mem_id}",
            headers=headers,
            json={"content": giant_text, "change_reason": "违规超限测试"},
        )
        assert r_upd_over.status_code == 422

        # 一键回滚至 v1（生成 v3 快照链，content 恢复为 v1）
        r_rb = client.post(
            f"/api/v1/memories/{mem_id}/rollback",
            headers=headers,
            json={"version_no": 1},
        )
        assert r_rb.status_code == 200
        assert r_rb.json()["item"]["current_version"] == 3
        assert "要点列表输出" in r_rb.json()["item"]["content"]

        r_vers = client.get(f"/api/v1/memories/{mem_id}/versions", headers=headers)
        assert r_vers.status_code == 200
        assert [v["version_no"] for v in r_vers.json()["versions"]] == [3, 2, 1]


def test_golden_queries_eval_delta_lock_and_budget_guard(tmp_path: Path) -> None:
    counter: dict[str, int] = {"calls": 0}
    transport = _make_mock_ai_transport(counter)
    settings = _make_phase4_settings(tmp_path)
    app = create_app(
        settings=settings,
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        # 对齐 Mock 向量维度 = 8
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE vector_index_registry SET embed_dim = 8, "
                    "table_name = CASE visibility_scope "
                    "WHEN 'PUBLIC_GROUP' THEN 'vec_public_bge_m3_8_g1' "
                    "ELSE 'vec_private_bge_m3_8_g1' END "
                    "WHERE status = 'ACTIVE'"
                )
            )

        # 分别创建并发布一条公开文档和一条私密文档
        r_pub = client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={
                "title": "开源硬件 PCB 设计准则",
                "public_content_md": "开源硬件 PCB 需要关注四层板阻抗匹配与供电隔离。",
                "private_note_md": "私密底价供应商报价仅主人可见。",
                "visibility_scope": "PUBLIC_GROUP",
                "doc_kind": "INSIGHT_CARD",
            },
        )
        assert r_pub.status_code == 200
        pub_doc_id = r_pub.json()["id"]
        assert client.post(
            f"/api/v1/kb/documents/{pub_doc_id}/publish", headers=headers, json={}
        ).status_code == 200

        r_priv = client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={
                "title": "私密供应商底价表",
                "public_content_md": "供应商私密底价机密协议条款。",
                "visibility_scope": "PRIVATE_OWNER",
                "doc_kind": "DOC_ARCHIVE",
            },
        )
        assert r_priv.status_code == 200
        priv_doc_id = r_priv.json()["id"]
        assert client.post(
            f"/api/v1/kb/documents/{priv_doc_id}/publish", headers=headers, json={}
        ).status_code == 200

        # 补齐参数校验：doc_ids 和 keywords 同时为空 -> 422
        assert (
            client.post(
                "/api/v1/evals/golden-queries",
                headers=headers,
                json={"title": "无效题", "query_text": "测试", "search_scope": "ALL"},
            ).status_code
            == 422
        )

        # 新建公开范围黄金题：即使期望私密 doc_id，PUBLIC_ONLY 检索也绝不可能命中私密文档
        r_gq = client.post(
            "/api/v1/evals/golden-queries",
            headers=headers,
            json={
                "title": "硬件PCB与防泄漏验证",
                "query_text": "开源硬件 PCB 与 供应商底价",
                "search_scope": "PUBLIC_ONLY",
                "expected_doc_ids": [pub_doc_id],
                "expected_keywords": ["阻抗匹配"],
            },
        )
        assert r_gq.status_code == 200
        gq_id = r_gq.json()["id"]

        # 第一次跑：delta 为 None，且 hits 绝不含 priv_doc_id
        r_run1 = client.post(
            "/api/v1/evals/golden-queries/run",
            headers=headers,
            json={"query_ids": [gq_id], "top_k": 5},
        )
        assert r_run1.status_code == 200
        res1 = r_run1.json()["results"][0]
        assert res1["score"] == 1.0
        assert res1["delta"] is None
        assert priv_doc_id not in res1["detail"]["hit_doc_ids"]

        # 变更期望关键词为未覆盖词后重跑：验证 delta 为负值精确计算
        assert (
            client.put(
                f"/api/v1/evals/golden-queries/{gq_id}",
                headers=headers,
                json={"expected_keywords": ["阻抗匹配", "不存在的关键指标XYZ"]},
            ).status_code
            == 200
        )
        r_run2 = client.post(
            "/api/v1/evals/golden-queries/run",
            headers=headers,
            json={"query_ids": [gq_id], "top_k": 5},
        )
        assert r_run2.status_code == 200
        res2 = r_run2.json()["results"][0]
        assert res2["prev_score"] == 1.0
        assert res2["score"] == 0.8
        assert res2["delta"] == -0.2

        # 验证并发锁 busy -> 409
        async def _assert_lock_conflict() -> None:
            await app.state.golden_eval._run_lock.acquire()
            try:
                r_busy = client.post(
                    "/api/v1/evals/golden-queries/run",
                    headers=headers,
                    json={"query_ids": [gq_id]},
                )
                assert r_busy.status_code == 409
            finally:
                app.state.golden_eval._run_lock.release()

        asyncio.run(_assert_lock_conflict())

        # 验证预算熔断态直返 429 且 0 HTTP 调用
        calls_before = counter["calls"]
        with app.state.core_db.session() as session:
            session.execute(
                text("UPDATE finops_daily_budget SET is_tripped = 1, tripped_reason = 'TEST_TRIP'")
            )
        r_tripped = client.post(
            "/api/v1/evals/golden-queries/run",
            headers=headers,
            json={"query_ids": [gq_id]},
        )
        assert r_tripped.status_code == 429
        assert counter["calls"] == calls_before


def test_attachment_preview_security_and_phase4_minimal_patches(tmp_path: Path) -> None:
    settings = _make_phase4_settings(tmp_path)
    app = create_app(settings=settings)

    with TestClient(app) as client:
        headers = _login_headers(client)
        raw_dir = settings.raw_attachments_dir
        img_file = raw_dir / "2026-11" / "sample.png"
        img_file.parent.mkdir(parents=True, exist_ok=True)
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

        html_file = raw_dir / "2026-11" / "evil.html"
        html_file.write_text("<script>alert(1)</script>", encoding="utf-8")

        outside_secret = tmp_path / "secret_outside.txt"
        outside_secret.write_text("TOP_SECRET", encoding="utf-8")

        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "INSERT INTO raw_messages (id, agent_id, profile_id, source_type, "
                    "visibility_scope, plain_text, msg_timestamp, status) "
                    "VALUES ('msg_p4_1', 'agent_dafeiyu', 'prof_incubation_main', 'QQ_GROUP', "
                    "'PUBLIC_GROUP', '搁置消息', 1732672800, 'DEFERRED')"
                )
            )
            for aid, rel, mime, fname in (
                ("att_png", "2026-11/sample.png", "image/png", "sample.png"),
                ("att_html", "2026-11/evil.html", "text/html", "evil.html"),
                ("att_trav", "../../secret_outside.txt", "text/plain", "secret_outside.txt"),
                ("att_missing", "2026-11/not_there.png", "image/png", "not_there.png"),
            ):
                session.execute(
                    text(
                        "INSERT INTO raw_attachments (id, raw_message_id, agent_id, profile_id, "
                        "attachment_type, original_filename, local_rel_path, mime_type, download_status) "
                        "VALUES (:id, 'msg_p4_1', 'agent_dafeiyu', 'prof_incubation_main', "
                        "'IMAGE', :fn, :rel, :mime, 'DOWNLOADED')"
                    ),
                    {"id": aid, "fn": fname, "rel": rel, "mime": mime},
                )

        # 未鉴权 401
        assert client.get("/api/v1/pipeline/attachments/att_png/preview").status_code == 401

        # 正常图片预览 + 安全头
        r_png = client.get("/api/v1/pipeline/attachments/att_png/preview", headers=headers)
        assert r_png.status_code == 200
        assert r_png.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in r_png.headers["content-security-policy"]
        assert r_png.headers["content-disposition"].startswith("inline")

        # HTML 文件禁止 inline 渲染，强制降级 attachment + octet-stream
        r_html = client.get("/api/v1/pipeline/attachments/att_html/preview", headers=headers)
        assert r_html.status_code == 200
        assert r_html.headers["content-type"] == "application/octet-stream"
        assert r_html.headers["content-disposition"].startswith("attachment")

        # 路径穿越返回 403，缺失文件返回 404
        assert client.get("/api/v1/pipeline/attachments/att_trav/preview", headers=headers).status_code == 403
        assert client.get("/api/v1/pipeline/attachments/att_missing/preview", headers=headers).status_code == 404

        # 补丁校验 1：/inbox/clusters?statuses=DEFERRED
        r_clu = client.get(
            "/api/v1/pipeline/inbox/clusters",
            headers=headers,
            params={"statuses": "DEFERRED"},
        )
        assert r_clu.status_code == 200
        assert r_clu.json()["total_clusters"] == 1

        # 补丁校验 2：PUT /system/scene-profile 持久化
        r_sc = client.put(
            "/api/v1/system/scene-profile",
            headers=headers,
            json={
                "scene_template": "TECH_RESEARCH",
                "dynamic_schema": {"fields": ["stack_tags", "root_cause"]},
            },
        )
        assert r_sc.status_code == 200
        assert r_sc.json()["runtime_context"]["scene_template"] == "TECH_RESEARCH"
        info_ctx = client.get("/api/v1/system/info", headers=headers).json()["runtime_context"]
        assert info_ctx["scene_template"] == "TECH_RESEARCH"
        assert info_ctx["dynamic_schema"]["fields"] == ["stack_tags", "root_cause"]

        # 补丁校验 3：autosave 乐观锁 409 & chunks 查询 & q 搜索 total
        r_doc = client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={
                "title": "并发测试文档",
                "public_content_md": "初始正文",
                "visibility_scope": "PUBLIC_GROUP",
            },
        )
        doc = r_doc.json()
        doc_id = doc["id"]
        ts1 = doc["updated_at"]

        r_auto_ok = client.patch(
            f"/api/v1/kb/documents/{doc_id}/autosave",
            headers=headers,
            json={"draft": {"public_content_md": "草稿1"}, "expected_updated_at": ts1},
        )
        assert r_auto_ok.status_code == 200

        # 重放旧时间戳 ts1 触发 409 Conflict
        r_auto_stale = client.patch(
            f"/api/v1/kb/documents/{doc_id}/autosave",
            headers=headers,
            json={"draft": {"public_content_md": "陈旧覆盖"}, "expected_updated_at": ts1},
        )
        assert r_auto_stale.status_code == 409
        assert r_auto_stale.json()["detail"]["code"] == "CONCURRENCY_CONFLICT"

        r_chunks = client.get(f"/api/v1/kb/documents/{doc_id}/chunks", headers=headers)
        assert r_chunks.status_code == 200
        assert r_chunks.json()["doc_id"] == doc_id

        r_search = client.get(
            "/api/v1/kb/documents", headers=headers, params={"q": "并发测试"}
        )
        assert r_search.status_code == 200
        assert r_search.json()["total"] == 1

        # 审查回归 1：save_dual_track 显式保存后必须清空 auto_saved_draft
        r_upd = client.put(
            f"/api/v1/kb/documents/{doc_id}",
            headers=headers,
            json={
                "title": "并发测试文档_已保存",
                "public_content_md": "显式保存最新正文",
                "visibility_scope": "PUBLIC_GROUP",
                "expected_updated_at": r_auto_ok.json()["saved_at"],
            },
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["auto_saved_draft"] is None
        assert r_upd.json()["public_content_md"] == "显式保存最新正文"

        # 审查回归 2：空目标作用域导出独立拆迁 ZIP 不触发 UnboundLocalError
        r_zip = client.post(
            "/api/v1/kb/export/migration-zip",
            headers=headers,
            json={"target_scope": "PRIVATE_OWNER", "include_raw_evidence": True},
        )
        assert r_zip.status_code == 200
        assert r_zip.headers["content-type"] == "application/zip"

        # 审查回归 3：Preflight 在 OneBot 在线时调用 get_group_member_info 与 heartbeat_age_sec
        async def _fake_member_info(_gid: str, _uid: str) -> dict[str, str]:
            return {"role": "admin"}

        app.state.onebot.connected = True
        app.state.onebot.last_heartbeat_at = time.monotonic() - 999.0
        app.state.onebot.get_group_member_info = _fake_member_info  # type: ignore[method-assign]
        r_pf = client.post("/api/v1/system/preflight-check", headers=headers)
        assert r_pf.status_code == 200
        pf_checks = {c["key"]: c for c in r_pf.json()["checks"]}
        assert pf_checks["napcat_ws"]["status"] == "warn"
        assert pf_checks["group_admin_role"]["status"] == "pass"


def test_phase4_zero_token_modules_ast_no_llm_imports() -> None:
    app_root = Path(__file__).resolve().parents[1] / "app"
    forbidden = {"httpx", "openai", "anthropic", "google.genai"}
    targets = [
        app_root / "memory" / "core_memory.py",
        app_root / "services" / "golden_eval.py",
        app_root / "services" / "preflight.py",
    ]
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{path}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{path}: {node.module}"
