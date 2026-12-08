"""Phase 8 单元测试：飞书公开/私密双 Wiki 零阻塞适配器、异步队列重试与全生命周期联动。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID
from app.main import create_app


def _make_phase8_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase8Password!2026",
        "jwt_secret_key": "phase8-test-jwt-secret-key-64-bytes-padded-000000000000000000",
        "siliconflow_api_key": "sk-sf-phase8-secret",
        "deepseek_api_key": "sk-ds-phase8-secret",
        "zhipu_api_key": "zp-phase8-secret",
        "backup_llm_api_key": "sk-bk-phase8-secret",
        "feishu_enabled": False,
        "feishu_app_id": "cli_phase8_app",
        "feishu_app_secret": "feishu_super_secret_8899",
        "feishu_public_space_id": "space_pub_1001",
        "feishu_private_space_id": "space_priv_2002",
        "feishu_max_attachment_mb": 1,
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase8Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _det_vec(seed: str, dim: int = 1024) -> list[float]:
    vec = [0.001] * dim
    vec[0] = 0.9 if "架构" in seed or "公开" in seed else 0.3
    vec[1] = 0.9 if "批注" in seed or "私密" in seed else 0.25
    vec[2] = 0.85 if "飞书" in seed else 0.15
    return vec


class FeishuWikiMemoryServer:
    """内存模拟飞书开放平台（Wiki v2 / Docx v1 / Drive v1）与模型服务。"""

    def __init__(self) -> None:
        self.spaces: dict[str, str] = {
            "space_pub_1001": "大肥鱼群公开知识Wiki",
            "space_priv_2002": "主人私密沉淀Wiki",
        }
        self.nodes: dict[str, dict[str, Any]] = {}
        self.docs: dict[str, list[dict[str, Any]]] = {}
        self.uploaded_media: list[dict[str, Any]] = []
        self.token_requests = 0
        self.feishu_calls = 0
        self.fail_next_node_ops = 0
        self.fail_next_delete_ops = 0
        self.fail_media_upload = False
        self.force_429_remaining = 0
        self.retry_after_header = "1"

    def transport(self) -> httpx.MockTransport:
        server = self

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            raw = request.content.decode("utf-8", errors="ignore") if request.content else "{}"

            # 1) Embedding & LLM Mock
            if path.endswith("/embeddings"):
                payload = json.loads(raw or "{}")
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
                        "usage": {"prompt_tokens": 10, "total_tokens": 10},
                    },
                )
            if path.endswith("/chat/completions"):
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": "Mock AI reply"}}],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                    },
                )

            # 2) Feishu OpenAPI Mock
            if "open.feishu.cn" in str(request.url) or path.startswith("/open-apis/"):
                server.feishu_calls += 1
                if path == "/open-apis/auth/v3/tenant_access_token/internal":
                    server.token_requests += 1
                    body = json.loads(raw or "{}")
                    if body.get("app_secret") != "feishu_super_secret_8899":
                        return httpx.Response(401, json={"code": 99991663, "msg": "invalid secret"})
                    return httpx.Response(
                        200,
                        json={
                            "code": 0,
                            "tenant_access_token": f"t-mock-token-{server.token_requests}",
                            "expire": 7200,
                        },
                    )

                if server.force_429_remaining > 0:
                    server.force_429_remaining -= 1
                    return httpx.Response(
                        429,
                        headers={"Retry-After": server.retry_after_header},
                        json={"code": 99991400, "msg": "rate limit exceeded"},
                    )

                if path.startswith("/open-apis/wiki/v2/spaces/get_node"):
                    token = request.url.params.get("token", "")
                    node = server.nodes.get(token)
                    if not node:
                        return httpx.Response(404, json={"code": 131005, "msg": "node not found"})
                    return httpx.Response(200, json={"code": 0, "data": {"node": node}})

                if path.startswith("/open-apis/wiki/v2/spaces/"):
                    parts = path.split("/")
                    # /open-apis/wiki/v2/spaces/{space_id}
                    if len(parts) == 6 and request.method == "GET":
                        sp_id = parts[5]
                        if sp_id not in server.spaces:
                            return httpx.Response(404, json={"code": 131002, "msg": "space not found"})
                        return httpx.Response(
                            200,
                            json={"code": 0, "data": {"space": {"space_id": sp_id, "name": server.spaces[sp_id]}}},
                        )

                    # /open-apis/wiki/v2/spaces/{space_id}/nodes
                    if len(parts) == 7 and parts[6] == "nodes" and request.method == "POST":
                        if server.fail_next_node_ops > 0:
                            server.fail_next_node_ops -= 1
                            return httpx.Response(503, json={"code": 50300, "msg": "feishu gateway busy"})
                        sp_id = parts[5]
                        body = json.loads(raw or "{}")
                        ntok = f"wikcn_{uuid.uuid4().hex[:10]}"
                        otok = f"doxcn_{uuid.uuid4().hex[:10]}"
                        node = {
                            "space_id": sp_id,
                            "node_token": ntok,
                            "obj_token": otok,
                            "obj_type": "docx",
                            "title": body.get("title", ""),
                        }
                        server.nodes[ntok] = node
                        server.docs[otok] = []
                        return httpx.Response(200, json={"code": 0, "data": {"node": node}})

                    # /open-apis/wiki/v2/spaces/{space_id}/nodes/{node_token}/update_title
                    if len(parts) == 9 and parts[8] == "update_title" and request.method == "POST":
                        if server.fail_next_node_ops > 0:
                            server.fail_next_node_ops -= 1
                            return httpx.Response(503, json={"code": 50300, "msg": "feishu gateway busy"})
                        sp_id, ntok = parts[5], parts[7]
                        node = server.nodes.get(ntok)
                        if not node or node["space_id"] != sp_id:
                            return httpx.Response(404, json={"code": 131005, "msg": "node not found"})
                        body = json.loads(raw or "{}")
                        node["title"] = body.get("title", node["title"])
                        return httpx.Response(200, json={"code": 0, "data": {}})

                    # /open-apis/wiki/v2/spaces/{space_id}/nodes/{node_token} DELETE
                    if len(parts) == 8 and parts[6] == "nodes" and request.method == "DELETE":
                        if server.fail_next_delete_ops > 0:
                            server.fail_next_delete_ops -= 1
                            return httpx.Response(503, json={"code": 50301, "msg": "delete busy"})
                        sp_id, ntok = parts[5], parts[7]
                        node = server.nodes.get(ntok)
                        if not node or node["space_id"] != sp_id:
                            return httpx.Response(404, json={"code": 131005, "msg": "node not found"})
                        server.nodes.pop(ntok, None)
                        return httpx.Response(200, json={"code": 0, "data": {}})

                if "/open-apis/docx/v1/documents/" in path:
                    parts = path.split("/")
                    doc_tok = parts[5]
                    cur_blocks = server.docs.setdefault(doc_tok, [])
                    if path.endswith("/children") and request.method == "GET":
                        page_size = int(request.url.params.get("page_size") or 500)
                        items = list(cur_blocks[:page_size])
                        return httpx.Response(
                            200,
                            json={
                                "code": 0,
                                "data": {"items": items, "has_more": len(cur_blocks) > page_size},
                            },
                        )
                    if path.endswith("/children/batch_delete") and request.method == "DELETE":
                        body = json.loads(raw or "{}")
                        s_i, e_i = int(body.get("start_index", 0)), int(body.get("end_index", 0))
                        del cur_blocks[s_i:e_i]
                        return httpx.Response(200, json={"code": 0, "data": {}})
                    if path.endswith("/children") and request.method == "POST":
                        body = json.loads(raw or "{}")
                        created = []
                        for blk in body.get("children") or []:
                            item = {"block_id": f"blk_{uuid.uuid4().hex[:8]}", **blk}
                            cur_blocks.append(item)
                            created.append(item)
                        return httpx.Response(200, json={"code": 0, "data": {"children": created}})
                    if request.method == "PATCH":
                        return httpx.Response(200, json={"code": 0, "data": {}})

                if path == "/open-apis/drive/v1/medias/upload_all":
                    if server.fail_media_upload:
                        return httpx.Response(413, json={"code": 1061004, "msg": "file too large"})
                    ftok = f"med_{uuid.uuid4().hex[:10]}"
                    server.uploaded_media.append({"file_token": ftok, "size": len(request.content or b"")})
                    return httpx.Response(200, json={"code": 0, "data": {"file_token": ftok}})

            return httpx.Response(404, json={"error": "unhandled mock path", "path": path})

        return httpx.MockTransport(handler)

    def client_factory(self) -> Callable[[], httpx.AsyncClient]:
        t = self.transport()
        return lambda: httpx.AsyncClient(transport=t)


def test_feishu_disabled_zero_blocking_and_same_space_guard(tmp_path: Path) -> None:
    """飞书关闭时 100% 零阻塞本地运行；同空间 ID 防误配置拦截且 Preflight 绝不泄露密钥。"""
    server = FeishuWikiMemoryServer()
    app = create_app(
        settings=_make_phase8_settings(
            tmp_path / "same_sp",
            feishu_enabled=True,
            feishu_public_space_id="space_same_999",
            feishu_private_space_id="space_same_999",
        ),
        http_client_factory=server.client_factory(),
    )
    with TestClient(app) as client:
        headers = _login_headers(client)
        pf = client.post("/api/v1/system/preflight-check", headers=headers)
        assert pf.status_code == 200
        assert "feishu_super_secret_8899" not in pf.text
        checks = {c["key"]: c for c in pf.json()["checks"]}
        assert checks["feishu_wiki"]["status"] == "warn"
        assert checks["feishu_wiki"]["blocking"] is False

        tog = client.put("/api/v1/exports/feishu/toggle", headers=headers, json={"enabled": True})
        assert tog.status_code == 422

    # 飞书关闭态下：0 飞书 HTTP 调用，本地 Markdown 导出照常成功
    server2 = FeishuWikiMemoryServer()
    app2 = create_app(
        settings=_make_phase8_settings(tmp_path / "off", feishu_enabled=False),
        http_client_factory=server2.client_factory(),
    )
    with TestClient(app2) as client2:
        h2 = _login_headers(client2)
        pf2 = client2.post("/api/v1/system/preflight-check", headers=h2)
        assert pf2.status_code == 200
        checks2 = {c["key"]: c for c in pf2.json()["checks"]}
        assert checks2["feishu_wiki"]["status"] == "pass"

        iso = app2.state.isolation
        doc = iso.save_dual_track(
            None,
            title="纯本地验证文档",
            public_content_md="飞书关闭时纯本地照常导出。",
            private_note_md="仅本地私密留档。",
            visibility_scope="PUBLIC_GROUP",
        )
        asyncio.run(iso.publish_document(doc["id"], change_summary="pub local"))
        assert server2.feishu_calls == 0


def test_feishu_dual_space_isolation_backfill_degrade_and_retry(tmp_path: Path) -> None:
    """历史补推、双空间硬隔离、同源批注分流、超限附件降级、429退避失败标红与一键重试。"""
    server = FeishuWikiMemoryServer()
    app = create_app(
        settings=_make_phase8_settings(tmp_path, feishu_enabled=False, feishu_max_attachment_mb=1),
        http_client_factory=server.client_factory(),
    )
    with TestClient(app) as client:
        headers = _login_headers(client)
        iso = app.state.isolation

        # 先在飞书关闭期间造 1 份普通附件(<1MB) + 1 份超限大附件(>1MB)并发布双轨文档
        raw_dir = app.state.settings.raw_attachments_dir
        small_rel = "202612/small_note.txt"
        big_rel = "202612/huge_video.bin"
        (raw_dir / "202612").mkdir(parents=True, exist_ok=True)
        (raw_dir / small_rel).write_bytes(b"hello feishu small attachment")
        (raw_dir / big_rel).write_bytes(b"X" * (1200 * 1024))
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "INSERT INTO raw_attachments(id, agent_id, profile_id, attachment_type, "
                    "original_filename, mime_type, file_size_bytes, sha256_hash, "
                    "download_status, local_rel_path, parse_status) VALUES "
                    "('att_sm', :aid, :pid, 'DOCUMENT', 'small_note.txt', 'text/plain', 29, 'aaaa1111bbbb2222', 'DOWNLOADED', :sr, 'PARSED'), "
                    "('att_bg', :aid, :pid, 'DOCUMENT', 'huge_video.bin', 'application/octet-stream', :bsz, 'cccc3333dddd4444', 'DOWNLOADED', :br, 'PARSED')"
                ),
                {
                    "aid": DEFAULT_AGENT_ID,
                    "pid": DEFAULT_PROFILE_ID,
                    "sr": small_rel,
                    "br": big_rel,
                    "bsz": 1200 * 1024,
                },
            )

        hist_doc = iso.save_dual_track(
            None,
            title="历史架构设计稿",
            public_content_md="# 背景\n这是公开群聊沉淀。",
            private_note_md="主人私密报价底线 888 元，严禁外泄。",
            visibility_scope="PUBLIC_GROUP",
            topic_name="架构演进",
            tags=["架构"],
            source_att_ids=["att_sm", "att_bg"],
        )
        asyncio.run(iso.publish_document(hist_doc["id"], change_summary="v1 local"))
        assert server.feishu_calls == 0

        # 运行期免重启开启飞书同步 -> 连通校验 -> 一键补推历史条目（主公开 + 同源私密批注共 2 篇）
        assert client.put("/api/v1/exports/feishu/toggle", headers=headers, json={"enabled": True}).status_code == 200
        conn = client.post("/api/v1/exports/feishu/test-connection", headers=headers)
        assert conn.status_code == 200 and conn.json()["ok"] is True

        bf = client.post("/api/v1/exports/feishu/backfill", headers=headers, json={})
        assert bf.status_code == 200
        assert bf.json()["enqueued_count"] == 2
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))

        # 校验双空间物理隔离与超限附件降级
        pub_nodes = [n for n in server.nodes.values() if n["space_id"] == "space_pub_1001"]
        priv_nodes = [n for n in server.nodes.values() if n["space_id"] == "space_priv_2002"]
        assert len(pub_nodes) == 1
        assert len(priv_nodes) == 1

        pub_blocks_dump = json.dumps(server.docs[pub_nodes[0]["obj_token"]], ensure_ascii=False)
        priv_blocks_dump = json.dumps(server.docs[priv_nodes[0]["obj_token"]], ensure_ascii=False)
        assert "公开群聊沉淀" in pub_blocks_dump
        assert "888 元" not in pub_blocks_dump
        assert "888 元" in priv_blocks_dump
        assert "已自动降级" in pub_blocks_dump and "huge_video.bin" in pub_blocks_dump
        assert len(server.uploaded_media) == 2

        # 模拟连续失败 3 次（触发 FAILED 标红）-> 一键重试成功
        server.fail_next_node_ops = 5
        fail_doc = iso.save_dual_track(
            None,
            title="断网失败测试卡",
            public_content_md="测试断网标红并保留原报错。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
        )
        asyncio.run(iso.publish_document(fail_doc["id"], change_summary="pub fail"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        # 处理完 3 次重试
        for _ in range(3):
            asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))

        st_failed = client.get("/api/v1/exports/feishu/status", headers=headers).json()
        assert st_failed["mapping_counts"]["FAILED"] == 1
        kb_failed = client.get("/api/v1/kb/documents?sync_status=FAILED", headers=headers).json()
        assert kb_failed["total"] == 1 and kb_failed["items"][0]["id"] == fail_doc["id"]

        server.fail_next_node_ops = 0
        retry_res = client.post("/api/v1/exports/feishu/retry-failed", headers=headers, json={})
        assert retry_res.status_code == 200 and retry_res.json()["retried_count"] == 1
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))
        st_ok = client.get("/api/v1/exports/feishu/status", headers=headers).json()
        assert st_ok["mapping_counts"]["FAILED"] == 0
        assert st_ok["mapping_counts"]["SYNCED"] == 3


def test_feishu_edit_deprecate_migrate_hard_purge_and_restart_recovery(tmp_path: Path) -> None:
    """编辑原地更新、废弃前置[已废弃]、密级降级撤回、硬清除外键级联快照删节点、重启续跑 EXPORT_SYNC。"""
    server = FeishuWikiMemoryServer()
    app = create_app(
        settings=_make_phase8_settings(tmp_path, feishu_enabled=True),
        http_client_factory=server.client_factory(),
    )
    with TestClient(app) as client:
        headers = _login_headers(client)
        iso = app.state.isolation

        d = iso.save_dual_track(
            None,
            title="动态生命周期测试卡",
            public_content_md="第一版公开结论。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
        )
        asyncio.run(iso.publish_document(d["id"], change_summary="v1"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))

        first_detail = client.get(f"/api/v1/kb/documents/{d['id']}", headers=headers).json()
        fs_sync_1 = next(s for s in first_detail["external_syncs"] if s["adapter_name"] == "feishu_wiki")
        orig_node_token = fs_sync_1["external_node_id"]
        assert orig_node_token in server.nodes

        # 1) 编辑再发布 -> 原地更新同一 node_token
        iso.save_dual_track(
            d["id"],
            title="动态生命周期测试卡",
            public_content_md="第二版原地更新结论。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
        )
        asyncio.run(iso.publish_document(d["id"], change_summary="v2"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))
        second_detail = client.get(f"/api/v1/kb/documents/{d['id']}", headers=headers).json()
        fs_sync_2 = next(s for s in second_detail["external_syncs"] if s["adapter_name"] == "feishu_wiki")
        assert fs_sync_2["external_node_id"] == orig_node_token
        assert "第二版原地更新结论" in json.dumps(
            server.docs[server.nodes[orig_node_token]["obj_token"]], ensure_ascii=False
        )

        # 2) 标记废弃 -> 保留节点，标题前置 [已废弃] + 正文顶部告警块
        iso.deprecate_document(d["id"], reason="已有新规范替代")
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))
        assert orig_node_token in server.nodes
        assert server.nodes[orig_node_token]["title"].startswith("[已废弃]")
        assert "已有新规范替代" in json.dumps(
            server.docs[server.nodes[orig_node_token]["obj_token"]], ensure_ascii=False
        )

        # 3) 将已发布文档公开降级私密 -> 原公开节点撤回删除，私密空间建新节点
        asyncio.run(iso.publish_document(d["id"], change_summary="v3 republish"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))
        mig = asyncio.run(iso.migrate_visibility(d["id"], "PRIVATE_OWNER"))
        assert mig["external_trace_warning"] is True
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))
        assert orig_node_token not in server.nodes
        priv_nodes = [n for n in server.nodes.values() if n["space_id"] == "space_priv_2002"]
        assert len(priv_nodes) == 1
        priv_token = priv_nodes[0]["node_token"]

        # 4) 软删入回收站再硬清除 -> 即使 kb_documents 与 external_sync_mappings 级联删除，异步任务仍按快照删除飞书节点
        iso.soft_delete_to_recycle_bin(d["id"])
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))
        assert priv_token not in server.nodes

        # 再测一次直接硬清除刚发布的节点
        d2 = iso.save_dual_track(
            None,
            title="硬清除快照防泄漏",
            public_content_md="即将硬清除。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
        )
        asyncio.run(iso.publish_document(d2["id"], change_summary="v1"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))
        d2_node = client.get(f"/api/v1/kb/documents/{d2['id']}", headers=headers).json()["external_syncs"]
        d2_tok = next(s["external_node_id"] for s in d2_node if s["adapter_name"] == "feishu_wiki")
        assert d2_tok in server.nodes

        iso.hard_purge_document(d2["id"])
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0))
        assert d2_tok not in server.nodes

        # 5) recover_stale_jobs 对 EXPORT_SYNC 的重启豁免与 RUNNING->QUEUED 恢复验证
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "INSERT INTO async_jobs(id, job_type, payload_json, status) VALUES "
                    "('job_sync_run', 'EXPORT_SYNC', '{}', 'RUNNING'), "
                    "('job_other_run', 'INITIAL_SCREEN', '{}', 'RUNNING')"
                )
            )
        app.state.scheduler_jobs.recover_stale_jobs(stale_minutes=0)
        with app.state.core_db.session() as session:
            st_sync = session.execute(
                text("SELECT status FROM async_jobs WHERE id = 'job_sync_run'")
            ).scalar_one()
            st_other = session.execute(
                text("SELECT status FROM async_jobs WHERE id = 'job_other_run'")
            ).scalar_one()
        assert st_sync == "QUEUED"
        assert st_other == "FAILED"


def test_feishu_reviewer_regressions_race_delete_and_rate_limit(tmp_path: Path) -> None:
    """覆盖审核发现回归：latest_nickname / 429浮点Retry-After / 媒体上传降级 / 删库并发截断 / 迁移DELETE失败捞回 / >50块与分页清空 / 404自愈。"""
    server = FeishuWikiMemoryServer()
    app = create_app(
        settings=_make_phase8_settings(tmp_path / "reg", feishu_enabled=True),
        http_client_factory=server.client_factory(),
    )
    with TestClient(app) as client:
        app.state.feishu_sync.retry_delays = (0.05, 0.05, 0.05)
        # 1) 未鉴权拦截
        assert client.get("/api/v1/exports/feishu/status").status_code == 401
        headers = _login_headers(client)
        iso = app.state.isolation

        # 2) member_identities.latest_nickname 查询与 DRAFT retry-export 400 校验
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "INSERT INTO member_identities(qq_user_id, latest_nickname, is_master, first_seen_at, last_seen_at) "
                    "VALUES ('200088', '飞书测试阿鱼', 0, '2026-12-01T10:00:00+08:00', '2026-12-01T10:00:00+08:00')"
                )
            )
        draft = iso.save_dual_track(
            None,
            title="未定稿草稿",
            public_content_md="禁止直接外推。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
            proposer_qq_id="200088",
        )
        draft_retry = client.post(f"/api/v1/kb/documents/{draft['id']}/export/retry", headers=headers)
        assert draft_retry.status_code == 400
        assert "草稿" in draft_retry.json()["detail"]

        # 关闭总开关发布后再开启用 backfill_pending 验证 latest_nickname 真实写入
        assert (
            client.put("/api/v1/exports/feishu/toggle", json={"enabled": False}, headers=headers).status_code
            == 200
        )
        asyncio.run(iso.publish_document(draft["id"], change_summary="hist"))
        assert (
            client.put("/api/v1/exports/feishu/toggle", json={"enabled": True}, headers=headers).status_code
            == 200
        )

        bf = client.post("/api/v1/exports/feishu/backfill", json={"limit": 50}, headers=headers)
        assert bf.status_code == 200
        assert bf.json()["enqueued_count"] >= 1
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        assert len(server.nodes) == 1
        backfill_node = next(iter(server.nodes.values()))
        assert "飞书测试阿鱼" in json.dumps(server.docs[backfill_node["obj_token"]], ensure_ascii=False)

        # 3) HTTP 429 浮点 Retry-After("1.5") 退避 & 媒体上传失败降级
        raw_dir = app.state.settings.raw_attachments_dir / "att_reg"
        raw_dir.mkdir(parents=True, exist_ok=True)
        img_file = raw_dir / "diag.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "INSERT INTO raw_attachments(id, agent_id, profile_id, raw_message_id, attachment_type, "
                    "original_filename, file_size_bytes, sha256_hash, local_rel_path, download_status, parse_status, created_at) "
                    "VALUES ('att_reg_img', :aid, :pid, NULL, 'IMAGE', 'diag.png', 72, 'deadbeef', "
                    "'att_reg/diag.png', 'DOWNLOADED', 'PARSED', '2026-12-01T10:00:00+08:00')"
                ),
                {"aid": DEFAULT_AGENT_ID, "pid": DEFAULT_PROFILE_ID},
            )

        long_lines = "\n".join(f"- 要点 {i}：用于覆盖 >50 块分页分批追加" for i in range(62))
        d_rate = iso.save_dual_track(
            None,
            title="限流分页与上传降级回归",
            public_content_md=long_lines,
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
            source_att_ids=["att_reg_img"],
        )
        server.retry_after_header = "1.5"
        server.force_429_remaining = 1
        server.fail_media_upload = True
        asyncio.run(iso.publish_document(d_rate["id"], change_summary="v1"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        # 因 429 重试后处于 QUEUED，再驱一次即完成同步，且媒体上传失败被降级不阻断 SYNCED
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        d_detail = client.get(f"/api/v1/kb/documents/{d_rate['id']}", headers=headers).json()
        sync_rec = next(s for s in d_detail["external_syncs"] if s["adapter_name"] == "feishu_wiki")
        assert sync_rec["sync_status"] == "SYNCED"
        assert int(sync_rec["retry_count"]) == 0
        rate_tok = sync_rec["external_node_id"]
        rate_obj = server.nodes[rate_tok]["obj_token"]
        assert len(server.docs[rate_obj]) > 55
        assert "飞书媒体上传降级" in json.dumps(server.docs[rate_obj], ensure_ascii=False)

        # 预填 520 个旧块测试 >500 分页 batch_delete 清空 + 远端 404 自愈重建
        server.fail_media_upload = False
        server.docs[rate_obj].extend({"block_id": f"old_{i}", "block_type": 2} for i in range(520))
        d_edit = iso.save_dual_track(
            d_rate["id"],
            title="分页清空回归",
            public_content_md="只保留新正文。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
        )
        asyncio.run(iso.publish_document(d_edit["id"], change_summary="v2-page-clear"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        assert len(server.docs[rate_obj]) < 20

        # 远端被人工删除 -> 重试导出自动 404 自愈重建新节点
        server.nodes.pop(rate_tok, None)
        heal_resp = client.post(f"/api/v1/kb/documents/{d_rate['id']}/export/retry", headers=headers)
        assert heal_resp.status_code == 200
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        healed_detail = client.get(f"/api/v1/kb/documents/{d_rate['id']}", headers=headers).json()
        healed_node = next(
            s["external_node_id"] for s in healed_detail["external_syncs"] if s["adapter_name"] == "feishu_wiki"
        )
        assert healed_node and healed_node != rate_tok and healed_node in server.nodes

        # 4) Queued UPSERT + hard_purge 并发截断：不得创建飞书孤儿节点
        before_count = len(server.nodes)
        server.fail_next_node_ops = 1
        d_race = iso.save_dual_track(
            None,
            title="排队中被硬删除竞态拦截",
            public_content_md="绝对不该出现在飞书里。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
        )
        asyncio.run(iso.publish_document(d_race["id"], change_summary="v1"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        # 首轮失败后任务处于 QUEUED，此时直接硬清除本地文档
        iso.hard_purge_document(d_race["id"])
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        assert len(server.nodes) == before_count
        assert all(n["title"] != "排队中被硬删除竞态拦截" for n in server.nodes.values())

        # 5) 跨空间迁移时旧公开节点 DELETE 彻底失败 -> 新私密空间保持 SYNCED，且 retry-failed 能捞回删除泄漏旧节点
        d_mig = iso.save_dual_track(
            None,
            title="迁移Delete失败捞回验证",
            public_content_md="准备降级。",
            private_note_md="",
            visibility_scope="PUBLIC_GROUP",
        )
        asyncio.run(iso.publish_document(d_mig["id"], change_summary="v1"))
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        old_pub_node = next(
            s["external_node_id"]
            for s in client.get(f"/api/v1/kb/documents/{d_mig['id']}", headers=headers).json()["external_syncs"]
            if s["adapter_name"] == "feishu_wiki"
        )
        server.fail_next_delete_ops = 5
        asyncio.run(iso.migrate_visibility(d_mig["id"], "PRIVATE_OWNER"))
        for _ in range(4):
            asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        mig_detail = client.get(f"/api/v1/kb/documents/{d_mig['id']}", headers=headers).json()
        mig_sync = next(s for s in mig_detail["external_syncs"] if s["adapter_name"] == "feishu_wiki")
        assert mig_sync["visibility_scope"] == "PRIVATE_OWNER"
        assert mig_sync["sync_status"] == "SYNCED"
        # 旧公开节点仍暂存于远端且队列记录 FAILED
        assert old_pub_node in server.nodes
        status_now = client.get("/api/v1/exports/feishu/status", headers=headers).json()
        assert status_now["queue_stats"]["failed"] >= 1

        # 修复远端后调用 retry-failed 捞回执行并彻底清理旧公开节点
        server.fail_next_delete_ops = 0
        rf = client.post("/api/v1/exports/feishu/retry-failed", json={}, headers=headers)
        assert rf.status_code == 200
        assert d_mig["id"] in rf.json()["doc_ids"]
        asyncio.run(app.state.feishu_sync.wait_until_idle(timeout=5.0, ignore_backoff=True))
        assert old_pub_node not in server.nodes
        assert client.get("/api/v1/exports/feishu/status", headers=headers).json()["queue_stats"]["failed"] == 0


def test_phase8_feishu_probe_timeout_and_error_detail(tmp_path: Path, monkeypatch: Any) -> None:
    """验证飞书探测超时返回可读中文提示，且 preflight_probe 给予冷启动 Token 足够余量。"""
    settings = _make_phase8_settings(tmp_path, feishu_enabled=True)
    app = create_app(settings=settings)
    with TestClient(app):
        feishu_sync = app.state.feishu_sync

        async def _slow_token(*, force_refresh: bool = False, timeout_sec: float = 10.0) -> str:
            await asyncio.sleep(0.2)
            return "t-never"

        monkeypatch.setattr(feishu_sync.client, "get_tenant_access_token", _slow_token)
        timeout_res = asyncio.run(feishu_sync.test_connection(timeout_sec=0.05))
        assert timeout_res["ok"] is False
        assert "超时" in str(timeout_res["error"])

        seen_timeouts: list[float] = []

        async def _ok_test_connection(*, timeout_sec: float = 8.0) -> dict[str, Any]:
            seen_timeouts.append(timeout_sec)
            return {
                "ok": True,
                "public_ok": True,
                "private_ok": True,
                "public_space": {"space_id": settings.feishu_public_space_id},
                "private_space": {"space_id": settings.feishu_private_space_id},
                "error": None,
                "latency_ms": 120,
            }

        monkeypatch.setattr(feishu_sync, "test_connection", _ok_test_connection)
        probe_res = asyncio.run(feishu_sync.preflight_probe())
        assert probe_res["status"] == "pass"
        assert seen_timeouts and seen_timeouts[0] >= 4.0
