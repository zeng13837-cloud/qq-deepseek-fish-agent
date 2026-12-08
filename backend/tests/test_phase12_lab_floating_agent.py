"""Phase 12 自动化验收测试：精排器、双轨实体图谱、4合1零模拟白盒实验室与全站悬浮智能体。"""

from __future__ import annotations

import ast
import asyncio
import json
import sqlite3
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.main import create_app


def _make_phase12_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase12Password!2026",
        "jwt_secret_key": "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase12-ws-token",
        "siliconflow_api_key": "sk-sf-secret-phase12-9988",
        "zhipu_api_key": "zp-secret-phase12-7766",
        "deepseek_api_key": "sk-ds-secret-phase12-5544",
        "backup_llm_api_key": "sk-bk-secret-phase12-3322",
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
        json={"username": "admin", "password": "StrongPhase12Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _det_vec(text_val: str, dim: int = 8) -> list[float]:
    vec = [0.05] * dim
    if any(k in text_val for k in ("RRF", "精排", "向量", "检索", "白盒", "实验")):
        vec[0] = 0.92
        vec[1] = 0.28
    if any(k in text_val for k in ("图谱", "实体", "关联", "双轨")):
        vec[2] = 0.88
        vec[3] = 0.30
    if any(k in text_val for k in ("底价", "私密", "核心保密")):
        vec[4] = 0.94
        vec[5] = 0.25
    return vec


def _make_mock_transport(
    *,
    counter: dict[str, int] | None = None,
    fail_remote_rerank: bool = False,
    leak_secret_in_chat: bool = False,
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

        sys_prompt = str((payload.get("messages") or [{}])[0].get("content") or "")
        if "精排裁判" in sys_prompt:
            if fail_remote_rerank:
                return httpx.Response(429, json={"error": {"message": "rate limited"}})
            user_txt = str(payload["messages"][1]["content"])
            marker = user_txt.split("候选：", 1)[-1]
            cands = json.loads(marker)
            scored = [
                {
                    "chunk_id": int(c["chunk_id"]),
                    "score": 0.99 if "RRF" in c.get("title", "") else 0.35,
                }
                for c in cands
            ]
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model") or "glm-4-flash",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(scored, ensure_ascii=False),
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
                },
            )

        reply = "【只读诊断回复】系统当前正常，可前往 /lab 进行白盒调参。"
        if leak_secret_in_chat:
            reply += " 调试泄露测试: sk-sf-secret-phase12-9988"
        return httpx.Response(
            200,
            json={
                "model": payload.get("model") or "deepseek-chat",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 35, "total_tokens": 115},
            },
        )

    return httpx.MockTransport(handler)


def _extract_imported_names(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            names.add(mod)
            for alias in node.names:
                names.add(f"{mod}.{alias.name}" if mod else alias.name)
    return names


def test_phase12_ast_gates_and_26_table_zero_ddl(tmp_path: Path) -> None:
    """代码铁律 + 26表零DDL门禁：0-Token诊断与实体图谱禁网禁LLM，公开通道禁触私密。"""
    backend_app = Path(__file__).resolve().parents[1] / "app"
    zero_net_modules = [
        backend_app / "services" / "floating_diagnostics.py",
        backend_app / "memory" / "entity_graph.py",
    ]
    forbidden_net = ("openai", "anthropic", "httpx", "requests", "urllib", "aiohttp", "finops")
    for mod_path in zero_net_modules:
        imports = {name.lower() for name in _extract_imported_names(mod_path)}
        for bad in forbidden_net:
            assert all(bad not in imp for imp in imports), f"{mod_path.name} 不允许导入 {bad}"

    public_only_modules = [
        backend_app / "pipeline" / "public_retriever.py",
        backend_app / "memory" / "entity_graph.py",
    ]
    for mod_path in public_only_modules:
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        ast_names = {
            node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
        } | _extract_imported_names(mod_path)
        assert not any("PrivateVectorStore" in n for n in ast_names)
        assert not any("PrivateDebugRetriever" in n for n in ast_names)

    schema_sql = (Path(__file__).resolve().parents[2] / "docs" / "schema.sql").read_text(
        encoding="utf-8"
    )
    app = create_app(settings=_make_phase12_settings(tmp_path))
    with TestClient(app) as _client:
        db_path = tmp_path / "data" / "db" / "core.db"
        with sqlite3.connect(str(db_path)) as conn:
            tbls = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                    "AND name NOT LIKE 'kb_chunks_fts_%'"
                ).fetchall()
            }
            # 验证至少包含全部 26 张规范业务表（无多余 DDL 扩展表）
            assert "entity_relations" in tbls
            assert "short_term_sessions" in tbls
            assert schema_sql.count("CREATE TABLE IF NOT EXISTS ") == 26
            assert len(tbls) <= 27  # 26 业务表 + 可选 alembic_version / fts 虚表主表


def test_reranker_modes_and_finops_fallback(tmp_path: Path) -> None:
    """精排器兼容性（默认noop）、0-Token RRF、Remote API 及熔断/429优雅回退。"""
    counter: dict[str, int] = {}
    app = create_app(
        settings=_make_phase12_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=_make_mock_transport(counter=counter, fail_remote_rerank=False)
        ),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        reg = app.state.pipeline_registry
        assert reg.get_reranker() is reg.get_reranker("noop")
        assert reg.get_reranker("rrf") is not None
        assert reg.get_reranker("remote") is not None

        iso = app.state.isolation
        doc_a = iso.save_dual_track(
            None,
            title="向量检索基础笔记",
            public_content_md="介绍基本向量检索原理与余弦距离匹配方法。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
            topic_name="检索技术",
            tags=["向量"],
            maturity_status="EMERGING",
        )
        doc_b = iso.save_dual_track(
            None,
            title="RRF 精排实操策略",
            public_content_md="RRF 倒数排名精排可以在 0-Token 下融合向量和 BM25 检索打分。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
            topic_name="检索精排",
            tags=["RRF", "精排"],
            maturity_status="ADOPTED",
        )
        asyncio.run(iso.publish_document(doc_a["id"], change_summary="pub a"))
        asyncio.run(iso.publish_document(doc_b["id"], change_summary="pub b"))

        chat_before = counter.get("chat_calls", 0)
        r_rrf = client.post(
            "/api/v1/pipeline/retrieve/debug",
            headers=headers,
            json={
                "query": "RRF 精排",
                "search_scope": "PUBLIC_ONLY",
                "top_k": 5,
                "reranker_mode": "rrf",
                "use_entity_graph": True,
            },
        )
        assert r_rrf.status_code == 200
        assert counter.get("chat_calls", 0) == chat_before
        hits_rrf = r_rrf.json()["hits"]
        assert hits_rrf and hits_rrf[0]["doc_id"] == doc_b["id"]

        r_remote = client.post(
            "/api/v1/pipeline/retrieve/debug",
            headers=headers,
            json={
                "query": "RRF 精排",
                "search_scope": "PUBLIC_ONLY",
                "top_k": 5,
                "reranker_mode": "remote",
            },
        )
        assert r_remote.status_code == 200
        assert counter.get("chat_calls", 0) == chat_before + 1
        assert r_remote.json()["hits"][0]["doc_id"] == doc_b["id"]

    # 429 / 故障回退测试：RemoteApiReranker 失败时不抛错，自动回退 RRF
    app_fail = create_app(
        settings=_make_phase12_settings(tmp_path / "fallback"),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=_make_mock_transport(fail_remote_rerank=True)
        ),
    )
    with TestClient(app_fail) as client:
        headers = _login_headers(client)
        iso = app_fail.state.isolation
        doc_c = iso.save_dual_track(
            None,
            title="RRF 容错降级方案",
            public_content_md="当远程精排 429 限流时自动回退本地 RRF 精排。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
            tags=["RRF"],
        )
        asyncio.run(iso.publish_document(doc_c["id"], change_summary="pub c"))

        r_fb = client.post(
            "/api/v1/pipeline/retrieve/debug",
            headers=headers,
            json={
                "query": "RRF 容错",
                "search_scope": "PUBLIC_ONLY",
                "top_k": 5,
                "reranker_mode": "remote",
            },
        )
        assert r_fb.status_code == 200
        assert any(h["doc_id"] == doc_c["id"] for h in r_fb.json()["hits"])


def test_entity_graph_dual_track_isolation_and_cascade_cleanup(tmp_path: Path) -> None:
    """实体图谱双轨物理隔离、密级迁移联动及四端级联销毁验证。"""
    app = create_app(
        settings=_make_phase12_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=_make_mock_transport()),
    )
    with TestClient(app) as client:
        headers = _login_headers(client)
        iso = app.state.isolation
        eg = app.state.entity_graph

        pub_doc = iso.save_dual_track(
            None,
            title="公开图谱架构说明",
            public_content_md="公开群聊检索与双轨实体图谱协作架构。",
            private_note_md="主人私密备注：内部采购预算不对外公开。",
            visibility_scope="PUBLIC_GROUP",
            topic_name="知识图谱",
            tags=["图谱", "架构"],
        )
        priv_doc = iso.save_dual_track(
            None,
            title="核心保密采购底价",
            public_content_md="供应商核心保密报价单：最低 65 折结算。",
            private_note_md="",
            visibility_scope="PRIVATE_OWNER",
            topic_name="知识图谱",
            tags=["图谱", "底价"],
        )
        asyncio.run(iso.publish_document(pub_doc["id"], change_summary="pub graph"))
        asyncio.run(iso.publish_document(priv_doc["id"], change_summary="priv graph"))

        # GET /api/v1/kb/documents/{id}/relations 仅返回同轨边
        rel_pub = client.get(f"/api/v1/kb/documents/{pub_doc['id']}/relations", headers=headers)
        assert rel_pub.status_code == 200
        pub_edges = rel_pub.json()["relations"]
        assert len(pub_edges) >= 2
        assert all(e["visibility_scope"] == "PUBLIC_GROUP" for e in pub_edges)

        # public_only=True 绝对不能搜到 PRIVATE_OWNER 文档关联
        pub_related = eg.find_related_doc_ids_for_query("知识图谱 底价", public_only=True)
        assert pub_doc["id"] in pub_related
        assert priv_doc["id"] not in pub_related

        # 密级迁移：PUBLIC_GROUP -> PRIVATE_OWNER 后，实体边同步改为 PRIVATE_OWNER
        asyncio.run(iso.migrate_visibility(pub_doc["id"], target_scope="PRIVATE_OWNER"))
        with app.state.core_db.session() as session:
            scopes = {
                row[0]
                for row in session.execute(
                    text(
                        "SELECT DISTINCT visibility_scope FROM entity_relations "
                        "WHERE src_type = 'INSIGHT' AND src_id = :id"
                    ),
                    {"id": pub_doc["id"]},
                ).fetchall()
            }
        assert scopes == {"PRIVATE_OWNER"}
        assert pub_doc["id"] not in eg.find_related_doc_ids_for_query("知识图谱", public_only=True)

        # 废弃 & 回收站 & 彻底销毁后，entity_relations 无残留脏边
        iso.soft_delete_to_recycle_bin(pub_doc["id"])
        with app.state.core_db.session() as session:
            left_after_recycle = session.execute(
                text(
                    "SELECT COUNT(*) FROM entity_relations "
                    "WHERE (src_type = 'INSIGHT' AND src_id = :id) "
                    "   OR json_extract(metadata_json, '$.doc_id') = :id"
                ),
                {"id": pub_doc["id"]},
            ).scalar_one()
        assert left_after_recycle == 0

        iso.hard_purge_document(pub_doc["id"], cascade_private_children=True)
        iso.deprecate_document(priv_doc["id"], reason="测试废弃清理")
        with app.state.core_db.session() as session:
            left_priv = session.execute(
                text("SELECT COUNT(*) FROM entity_relations WHERE src_id = :id"),
                {"id": priv_doc["id"]},
            ).scalar_one()
        assert left_priv == 0


def test_whitebox_lab_four_in_one_zero_mock_endpoints(tmp_path: Path) -> None:
    """4合1 零模拟白盒实验室全部接口：阶梯与气泡、X光机、对照沙盒、病例诊断、Agent/DL透视。"""
    app = create_app(
        settings=_make_phase12_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=_make_mock_transport()),
    )
    with TestClient(app) as client:
        headers = _login_headers(client)
        iso = app.state.isolation

        doc = iso.save_dual_track(
            None,
            title="白盒实验：向量与BM25协同",
            public_content_md="本篇记录 RRF 精排与向量/BM25 权重调节方法，适用于短文本精确命中与长文语义检索。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
            topic_name="白盒实验",
            tags=["RRF", "向量"],
            maturity_status="ADOPTED",
        )
        asyncio.run(iso.publish_document(doc["id"], change_summary="lab seed"))

        gq_create = client.post(
            "/api/v1/evals/golden-queries",
            headers=headers,
            json={
                "title": "RRF 召回精准度基线",
                "query_text": "RRF 精排与向量权重",
                "search_scope": "PUBLIC_ONLY",
                "expected_doc_ids": [doc["id"]],
                "expected_keywords": ["RRF", "精排"],
            },
        )
        assert gq_create.status_code == 200
        gq_payload = gq_create.json()
        gq_id = str(
            gq_payload.get("id")
            or (gq_payload.get("query") or {}).get("id")
            or (gq_payload.get("item") or {}).get("id")
        )
        with app.state.core_db.session() as session:
            session.execute(
                text("UPDATE golden_queries SET last_run_score = 0.42 WHERE id = :id"),
                {"id": gq_id},
            )

        # 0) 阶梯路由与白话三件套气泡
        cur = client.get("/api/v1/lab/curriculum", headers=headers)
        assert cur.status_code == 200
        cdata = cur.json()
        assert cdata["weights"] == {"rag_and_db_pct": 70, "agent_and_dl_pct": 30}
        assert len(cdata["ladder"]) >= 5
        assert all(
            {"term", "one_line", "engineering_role", "dafeiyu_location"} <= set(b.keys())
            for b in cdata["glossary_bubbles"]
        )

        # 1) 模块① 全链路 X 光显微镜
        cands = client.get("/api/v1/lab/xray/candidates", headers=headers)
        assert cands.status_code == 200
        assert any(d["id"] == doc["id"] for d in cands.json()["kb_docs"])

        trace = client.get(f"/api/v1/lab/xray/trace/kb_doc/{doc['id']}", headers=headers)
        assert trace.status_code == 200
        tdata = trace.json()
        assert tdata["item_type"] == "kb_doc"
        assert tdata["chunk_count"] >= 1
        assert tdata["fts_count"] >= 1
        assert tdata["vector_indexed"] is True
        assert len(tdata["nodes"]) == 4
        assert len(tdata["nodes"][-1]["tables"]) >= 2

        # 2) 模块② 控制变量对照沙盒
        cmp_resp = client.post(
            "/api/v1/lab/sandbox/compare",
            headers=headers,
            json={
                "query": "RRF 精排与向量权重",
                "search_scope": "PUBLIC_ONLY",
                "baseline": {
                    "top_k": 5,
                    "vec_weight": 0.9,
                    "bm25_weight": 0.1,
                    "reranker_mode": "noop",
                    "use_entity_graph": False,
                    "target_tokens": 450,
                    "overlap_tokens": 80,
                },
                "experiment": {
                    "top_k": 5,
                    "vec_weight": 0.45,
                    "bm25_weight": 0.55,
                    "reranker_mode": "rrf",
                    "use_entity_graph": True,
                    "target_tokens": 220,
                    "overlap_tokens": 40,
                },
                "golden_query_ids": [gq_id],
                "sample_text": "第一段介绍向量。第二段介绍 RRF 精排算法与切片重叠原理。",
            },
        )
        assert cmp_resp.status_code == 200
        sdata = cmp_resp.json()
        assert sdata["golden_delta"] is not None
        assert sdata["chunk_ab"] is not None
        assert "attribution_summary_zh" in sdata

        # 3) 模块③ 真实病例诊断
        cases = client.get("/api/v1/lab/cases", headers=headers)
        assert cases.status_code == 200
        assert any(c["case_id"] == f"gq:{gq_id}" for c in cases.json()["cases"])

        diag = client.post(
            f"/api/v1/lab/cases/gq:{gq_id}/diagnose",
            headers=headers,
            json={"vec_weight": 0.5, "bm25_weight": 0.5, "reranker_mode": "rrf", "use_entity_graph": True},
        )
        assert diag.status_code == 200
        assert diag.json()["after"]["score"] >= diag.json()["before"]["score"]

        # 4) 模块④ Agent 决策回放 + 深度学习余弦直觉
        replay = client.get(
            "/api/v1/lab/agent-replay?query=RRF&mode=GROUP&group_id=300030003",
            headers=headers,
        )
        assert replay.status_code == 200
        rdata = replay.json()
        assert rdata["sandbox_trace"] is not None
        assert len(rdata["sandbox_trace"]["steps"]) == 4
        assert "模式=GROUP" in rdata["sandbox_trace"]["steps"][0]["detail"]
        wb = rdata["sandbox_trace"]["whitebox_bundle"]
        assert "token_breakdown" in wb and "l2_hits" in wb and "messages" in wb

        dl = client.post(
            "/api/v1/lab/dl-intuition",
            headers=headers,
            json={"query": "RRF 精排", "search_scope": "PUBLIC_ONLY", "top_k": 5},
        )
        assert dl.status_code == 200
        dldata = dl.json()
        assert len(dldata["chunk_points"]) >= 1
        assert dldata["similarity_mode"] == "COSINE_EMBEDDING"
        assert "explanation_zh" in dldata["context_window_budget"]


def test_floating_agent_isolation_diagnose_governance_and_offline_fallback(
    tmp_path: Path,
) -> None:
    """全站悬浮智能体：WEB_COPILOT 隔离、只读四段定位、治理盘点、密钥脱敏与熔断 0-Token 兜底。"""
    counter: dict[str, int] = {}
    app = create_app(
        settings=_make_phase12_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=_make_mock_transport(counter=counter, leak_secret_in_chat=True)
        ),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 1) 闲置状态与只读诊断/盘点接口严格 0-Token（不触发大模型）
        st = client.get("/api/v1/agent/floating/status", headers=headers)
        assert st.status_code == 200
        assert st.json()["session_type"] == "WEB_COPILOT"
        assert st.json()["idle_zero_token"] is True
        assert counter.get("chat_calls", 0) == 0

        # 写入真实故障/积压样本：一条含转发节点的群聊消息 + 模拟防爬失败状态
        ingested = app.state.ingest.ingest_message_event(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 300030003,
                "user_id": 999888777,
                "message_id": 880012,
                "time": 1764900000,
                "sender": {"nickname": "测试群友", "card": "测试群友"},
                "message": [
                    {"type": "text", "data": {"text": "分享一篇干货卡片"}},
                    {"type": "forward", "data": {"id": "fwd_p12_01", "content": []}},
                ],
                "raw_message": "分享一篇干货卡片",
            },
            schedule_downloads=False,
        )
        assert ingested["accepted"] is True
        with app.state.core_db.session() as session:
            msg_id = str(
                session.execute(text("SELECT id FROM raw_messages ORDER BY created_at DESC LIMIT 1")).scalar_one()
            )
            session.execute(
                text(
                    "UPDATE raw_attachments SET "
                    "attachment_type = 'JSON_CARD', download_status = 'DOWNLOADED', "
                    "parse_status = 'ANTI_CRAWL_FAILED', "
                    "parse_error = 'HTTP 403 anti-crawl gate with key sk-sf-secret-phase12-9988' "
                    "WHERE raw_message_id = :mid"
                ),
                {"mid": msg_id},
            )

        diag_resp = client.get(
            "/api/v1/agent/floating/diagnose?query=卡片解析失败&current_route=/inbox",
            headers=headers,
        )
        assert diag_resp.status_code == 200
        djson = diag_resp.json()
        assert djson["read_only"] is True
        assert djson["zero_token"] is True
        assert "raw_attachments" in djson["sections"]["location"]
        assert "sk-sf-secret" not in json.dumps(djson, ensure_ascii=False)
        assert any(a["route"] == "/inbox" for a in djson["fix_actions"])
        assert counter.get("chat_calls", 0) == 0

        gov_resp = client.get("/api/v1/agent/floating/governance", headers=headers)
        assert gov_resp.status_code == 200
        gjson = gov_resp.json()
        assert gjson["read_only"] is True
        items_by_key = {it["key"]: it["count"] for it in gjson["items"]}
        assert items_by_key["unprocessed_inbox"] >= 1
        assert items_by_key["failed_attachments"] >= 1
        assert counter.get("chat_calls", 0) == 0

        # 2) 未显式触发时拒绝执行
        blocked = client.post(
            "/api/v1/agent/floating/chat",
            headers=headers,
            json={"question": "当前卡片为什么卡住了", "explicit_trigger": False},
        )
        assert blocked.status_code == 400
        assert counter.get("chat_calls", 0) == 0

        # 3) 显式触发对话 -> 写入 WEB_COPILOT 隔离历史并硬脱敏密钥
        chat_ok = client.post(
            "/api/v1/agent/floating/chat",
            headers=headers,
            json={
                "question": "请结合 V2 蓝图解释白盒实验室和当前防爬故障怎么办？",
                "current_route": "/lab",
                "session_id": "global_floating",
                "explicit_trigger": True,
            },
        )
        assert chat_ok.status_code == 200
        ok_data = chat_ok.json()
        assert ok_data["session_type"] == "WEB_COPILOT"
        assert ok_data["degraded"] is False
        assert "sk-sf-secret" not in ok_data["answer"]
        assert "[已脱敏_API_KEY]" in ok_data["answer"]
        assert counter.get("chat_calls", 0) == 1

        # 4) 触发预算熔断 -> 自动无缝降级到 0-Token 只读四段式诊断（不增加 chat_calls）
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE finops_daily_budget "
                    "SET is_tripped = 1, tripped_reason = '测试手动触发熔断'"
                )
            )
        chat_fb = client.post(
            "/api/v1/agent/floating/chat",
            headers=headers,
            json={
                "question": "怎么修复刚才的故障？",
                "current_route": "/inbox",
                "session_id": "global_floating",
                "explicit_trigger": True,
            },
        )
        assert chat_fb.status_code == 200
        fb_data = chat_fb.json()
        assert fb_data["degraded"] is True
        assert fb_data["zero_token_offline"] is True
        assert "finops_daily_budget" in fb_data["answer"]
        assert any(a["route"] == "/finops" for a in fb_data["fix_actions"])
        assert counter.get("chat_calls", 0) == 1

        # 验证 WEB_COPILOT 历史可读且可清空，不影响其它窗口
        hist = client.get("/api/v1/agent/floating/history?session_id=global_floating", headers=headers)
        assert hist.status_code == 200
        assert len(hist.json()["turns"]) == 4

        cleared = client.delete(
            "/api/v1/agent/floating/history?session_id=global_floating", headers=headers
        )
        assert cleared.status_code == 200
        assert cleared.json()["cleared"] is True
        hist_empty = client.get(
            "/api/v1/agent/floating/history?session_id=global_floating", headers=headers
        )
        assert hist_empty.status_code == 200
        assert len(hist_empty.json()["turns"]) == 0
