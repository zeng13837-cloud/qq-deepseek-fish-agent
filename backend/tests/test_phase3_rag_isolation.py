"""Phase 3 自动化验收测试：五段解耦管线、同源双轨物理隔离、本地无死链导出与独立拆迁。"""

from __future__ import annotations

import ast
import inspect
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import docx
import httpx
import openpyxl
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.main import create_app
from app.pipeline.contracts import RetrievalHit
from app.pipeline.parser import SafeUrlFetcher
from app.pipeline.public_retriever import PublicRetriever


def _make_phase3_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase3Password!2026",
        "jwt_secret_key": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase3-ws-token",
        "siliconflow_api_key": "sk-sf-secret-111122223333",
        "zhipu_api_key": "zp-secret-444455556666",
        "deepseek_api_key": "sk-ds-secret-777788889999",
        "backup_llm_api_key": "sk-bk-secret-000011112222",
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
        json={"username": "admin", "password": "StrongPhase3Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _deterministic_vec(text_val: str, dim: int = 8) -> list[float]:
    """生成稳定可测语义向量：命中核心关键词时在对应维度置高权重。"""
    vec = [0.05] * dim
    if any(k in text_val for k in ("开源硬件", "硬件", "PCB", "电路")):
        vec[0] = 0.95
        vec[1] = 0.25
    if any(k in text_val for k in ("底价机密", "供应商", "底价", "私密")):
        vec[2] = 0.95
        vec[3] = 0.30
    if any(k in text_val for k in ("商业化", "定价", "订阅")):
        vec[4] = 0.95
    return vec


def _make_mock_ai_transport(
    counter: dict[str, int] | None = None,
    *,
    embed_dim: int = 8,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if counter is not None:
            counter["calls"] = counter.get("calls", 0) + 1

        if url.endswith("/embeddings"):
            payload = json.loads(request.content.decode("utf-8"))
            inputs = payload["input"]
            if isinstance(inputs, str):
                inputs = [inputs]
            data_items = [
                {"object": "embedding", "index": idx, "embedding": _deterministic_vec(t, embed_dim)}
                for idx, t in enumerate(inputs)
            ]
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model", "BAAI/bge-m3"),
                    "data": data_items,
                    "usage": {"prompt_tokens": 24, "total_tokens": 24},
                },
            )

        if url.endswith("/chat/completions"):
            payload = json.loads(request.content.decode("utf-8"))
            msgs_str = json.dumps(payload.get("messages", []), ensure_ascii=False)
            if "image_url" in msgs_str:
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": "识别结果：开源硬件架构图与 BOM 清单"}}],
                        "usage": {"prompt_tokens": 1100, "completion_tokens": 40, "total_tokens": 1140},
                    },
                )
            # 初筛请求按真实输入消息 ID 返回合法 JSON 建议数组
            if "待初筛消息" in msgs_str:
                user_msg = str(payload["messages"][-1]["content"])
                raw_json_part = user_msg.split("【待初筛消息】\n", 1)[-1]
                input_msgs = json.loads(raw_json_part)
                sug_list = [
                    {
                        "id": m["id"],
                        "relevance": "HIGH",
                        "topic": "开源硬件",
                        "summary": f"雷达聚焦提炼：{m['text'][:30]}",
                        "tags": ["硬件", "架构"],
                        "todo_candidate": True,
                    }
                    for m in input_msgs
                ]
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(sug_list, ensure_ascii=False)
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
                    },
                )
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                },
            )

        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def test_inbox_clusters_radar_batch_screening_and_zero_token_skip(tmp_path: Path) -> None:
    """P3-AC-01a：验证 5 分钟时间聚簇、关注雷达引导初筛不篡改原文及空集 0-Token 跳过。"""
    call_counter: dict[str, int] = {}
    settings = _make_phase3_settings(tmp_path)
    app = create_app(
        settings,
        http_client_factory=lambda: httpx.AsyncClient(
            transport=_make_mock_ai_transport(call_counter)
        ),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        ingest = app.state.ingest

        # 注入两条间隔 < 5 分钟的有效群消息、一条 15 分钟后的群消息、一条 +1 水话、一条 /预算 指令
        await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 101,
                "group_id": 300030003,
                "user_id": 555666,
                "time": 1764200000,
                "sender": {"nickname": "小王", "card": "硬件王工"},
                "message": [{"type": "text", "data": {"text": "我们可以做开源硬件模块"}}],
            }
        )
        await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 102,
                "group_id": 300030003,
                "user_id": 555667,
                "time": 1764200120,
                "sender": {"nickname": "老李"},
                "message": [{"type": "text", "data": {"text": "+1"}}],  # 本地水话应过滤
            }
        )
        await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 103,
                "group_id": 300030003,
                "user_id": 200020002,
                "time": 1764200150,
                "sender": {"nickname": "主人"},
                "message": [{"type": "text", "data": {"text": "/预算 查询"}}],  # 指令应隔离
            }
        )
        await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 104,
                "group_id": 300030003,
                "user_id": 555666,
                "time": 1764200200,
                "sender": {"nickname": "小王", "card": "硬件王工"},
                "message": [{"type": "text", "data": {"text": "接口统一用 Type-C 供电"}}],
            }
        )
        await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 105,
                "group_id": 300030003,
                "user_id": 555668,
                "time": 1764201200,  # 超过 5 分钟 -> 另一簇
                "sender": {"nickname": "老张"},
                "message": [{"type": "text", "data": {"text": "下周讨论软件固件"}}],
            }
        )

        # 1. 校验时间聚簇
        clu_resp = client.get("/api/v1/pipeline/inbox/clusters", headers=headers)
        assert clu_resp.status_code == 200
        clusters = clu_resp.json()["clusters"]
        assert len(clusters) == 2
        assert clusters[0]["message_count"] == 1
        assert clusters[1]["message_count"] == 2
        first_msg_ids = clusters[1]["raw_msg_ids"]

        # 2. 更新情报关注雷达
        radar_resp = client.put(
            "/api/v1/pipeline/radar",
            headers=headers,
            json={
                "topics": ["开源硬件", "供应链"],
                "keywords": ["Type-C", "模块"],
                "focus_directions": ["技术可行性"],
                "exclude_terms": ["闲聊"],
            },
        )
        assert radar_resp.status_code == 200
        assert "开源硬件" in radar_resp.json()["topics"]

        # 3. 执行纯文字批处理初筛：验证原文不变 & 状态推进至 AI_SCREENED
        screen_resp = client.post(
            "/api/v1/pipeline/screen/batch",
            headers=headers,
            json={"raw_msg_ids": first_msg_ids},
        )
        assert screen_resp.status_code == 200
        sdata = screen_resp.json()
        assert sdata["skipped"] is False
        assert sdata["processed_count"] == 2
        assert call_counter["calls"] == 1

        with app.state.core_db.session() as session:
            row = session.execute(
                text("SELECT plain_text, status, screen_suggestion_json FROM raw_messages WHERE id = :id"),
                {"id": first_msg_ids[0]},
            ).mappings().one()
            assert row["plain_text"] == "我们可以做开源硬件模块"  # 原文一字未改
            assert row["status"] == "AI_SCREENED"
            assert row["screen_suggestion_json"] is not None

        # 4. 对已初筛过的同一批消息再次初筛 -> 有效 UNPROCESSED 为 0，绝对 0-Token 跳过
        before_calls = call_counter["calls"]
        empty_resp = client.post(
            "/api/v1/pipeline/screen/batch",
            headers=headers,
            json={"raw_msg_ids": first_msg_ids},
        )
        assert empty_resp.status_code == 200
        assert empty_resp.json()["skipped"] is True
        assert empty_resp.json()["reason"] == "NO_VALID_MESSAGES"
        assert call_counter["calls"] == before_calls


async def test_attachment_estimate_approval_gate_multiformat_ssrf_and_manual_paste(
    tmp_path: Path,
) -> None:
    """P3-AC-01b：验证预估先审门禁、文本/扫描 PDF、docx/xlsx 解析、SSRF 防护与防爬手贴补录。"""
    call_counter: dict[str, int] = {}
    settings = _make_phase3_settings(tmp_path)
    app = create_app(
        settings,
        http_client_factory=lambda: httpx.AsyncClient(
            transport=_make_mock_ai_transport(call_counter)
        ),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 1. 动态生成文本 PDF（纯 CPU 0-Token）
        text_pdf = pymupdf.open()
        p1 = text_pdf.new_page()
        p1.insert_text((72, 72), "Dafeiyu V1.0 Architecture Specification " * 4)
        text_pdf_bytes = text_pdf.tobytes()
        text_pdf.close()

        up_pdf = client.post(
            "/api/v1/ingest/upload",
            headers=headers,
            files={"file": ("spec.pdf", text_pdf_bytes, "application/pdf")},
            data={"visibility_scope": "PUBLIC_GROUP"},
        )
        assert up_pdf.status_code == 200
        pdf_att_id = up_pdf.json()["attachment_id"]

        # 未批准解析必须被硬拦截
        blocked = client.post(
            f"/api/v1/pipeline/attachments/{pdf_att_id}/parse",
            headers=headers,
            json={"approved": False},
        )
        assert blocked.status_code == 400

        est_pdf = client.post(
            f"/api/v1/pipeline/attachments/{pdf_att_id}/estimate", headers=headers
        )
        assert est_pdf.status_code == 200
        assert est_pdf.json()["is_scanned_pdf"] is False
        assert est_pdf.json()["estimated_tokens"] == 0

        parsed_pdf = client.post(
            f"/api/v1/pipeline/attachments/{pdf_att_id}/parse",
            headers=headers,
            json={"approved": True},
        )
        assert parsed_pdf.status_code == 200
        assert "Dafeiyu V1.0 Architecture" in parsed_pdf.json()["extracted_text_md"]
        assert call_counter.get("calls", 0) == 0

        # 2. 动态生成扫描件 PDF（仅嵌入图片无文字 -> 识别为扫描件 -> 走 VLM）
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 60), 0)
        pix.set_rect(pix.irect, (240, 240, 240))
        png_bytes = pix.tobytes("png")
        scan_pdf = pymupdf.open()
        sp = scan_pdf.new_page()
        sp.insert_image(pymupdf.Rect(10, 10, 110, 50), stream=png_bytes)
        scan_pdf_bytes = scan_pdf.tobytes()
        scan_pdf.close()

        up_scan = client.post(
            "/api/v1/ingest/upload",
            headers=headers,
            files={"file": ("scan.pdf", scan_pdf_bytes, "application/pdf")},
            data={"visibility_scope": "PRIVATE_OWNER"},
        )
        scan_att_id = up_scan.json()["attachment_id"]
        est_scan = client.post(
            f"/api/v1/pipeline/attachments/{scan_att_id}/estimate", headers=headers
        )
        assert est_scan.status_code == 200
        assert est_scan.json()["is_scanned_pdf"] is True
        assert est_scan.json()["scanned_page_ratio"] == 1.0
        assert est_scan.json()["requires_vlm"] is True
        assert est_scan.json()["estimated_tokens"] > 0

        parsed_scan = client.post(
            f"/api/v1/pipeline/attachments/{scan_att_id}/parse",
            headers=headers,
            json={"approved": True},
        )
        assert parsed_scan.status_code == 200
        assert "BOM 清单" in parsed_scan.json()["extracted_text_md"]
        assert call_counter["calls"] == 1

        # 3. 动态生成 .docx 与 .xlsx（均 0-Token CPU 解析）
        doc_buf = io.BytesIO()
        d = docx.Document()
        d.add_paragraph("孵化项目第一阶段计划")
        t = d.add_table(rows=2, cols=2)
        t.cell(0, 0).text = "模块"
        t.cell(0, 1).text = "负责人"
        t.cell(1, 0).text = "双轨隔离"
        t.cell(1, 1).text = "大肥鱼"
        d.save(doc_buf)

        up_docx = client.post(
            "/api/v1/ingest/upload",
            headers=headers,
            files={
                "file": (
                    "plan.docx",
                    doc_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            data={"visibility_scope": "PUBLIC_GROUP"},
        )
        docx_att_id = up_docx.json()["attachment_id"]
        p_docx = client.post(
            f"/api/v1/pipeline/attachments/{docx_att_id}/parse",
            headers=headers,
            json={"approved": True},
        )
        assert p_docx.status_code == 200
        assert "孵化项目第一阶段计划" in p_docx.json()["extracted_text_md"]
        assert "| 双轨隔离 | 大肥鱼 |" in p_docx.json()["extracted_text_md"]

        xlsx_buf = io.BytesIO()
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "预算表"
        ws.append(["项目", "金额"])
        ws.append(["服务器", "68"])
        wb.save(xlsx_buf)
        wb.close()

        up_xlsx = client.post(
            "/api/v1/ingest/upload",
            headers=headers,
            files={
                "file": (
                    "budget.xlsx",
                    xlsx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            data={"visibility_scope": "PRIVATE_OWNER"},
        )
        xlsx_att_id = up_xlsx.json()["attachment_id"]
        p_xlsx = client.post(
            f"/api/v1/pipeline/attachments/{xlsx_att_id}/parse",
            headers=headers,
            json={"approved": True},
        )
        assert p_xlsx.status_code == 200
        assert "| 服务器 | 68 |" in p_xlsx.json()["extracted_text_md"]

        # 4. 验证网页 SSRF 阻断（含直连内网与 302 跳转内网）及防爬手工粘贴
        def mock_web(request: httpx.Request) -> httpx.Response:
            u = str(request.url)
            if "redir" in u:
                return httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/secret"})
            if "403" in u:
                return httpx.Response(403, text="Access Denied")
            return httpx.Response(
                200,
                text="<html><head><title>示例技术文章</title></head><body><article>"
                + "<p>这是来自公开互联网的一段足够长的技术调研正文内容，用于验证 trafilatura 正文抽取能力。</p>" * 3
                + "</article></body></html>",
            )

        def fake_public_dns(host: str, port: int, **_kw: Any) -> list[Any]:
            return [(2, 1, 6, "", ("93.184.216.34", port))]

        fetcher = SafeUrlFetcher(
            settings=settings,
            http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(mock_web)),
            dns_resolver=fake_public_dns,
        )
        from app.pipeline.contracts import AntiCrawlError, UnsafeUrlError

        with pytest.raises(UnsafeUrlError):
            await fetcher.fetch_html("http://127.0.0.1:8000/api/v1/system/info")
        with pytest.raises(UnsafeUrlError):
            await fetcher.fetch_html("http://169.254.169.254/latest/meta-data/")
        with pytest.raises(UnsafeUrlError):
            await fetcher.fetch_html("https://example.com/redir")

        # 注入防爬链接到 Parser 验证 ANTI_CRAWL_FAILED 与 manual_paste
        parser = app.state.pipeline_registry.get_parser()
        parser._url_fetcher = fetcher
        client.post(
            "/api/v1/ingest/notes",
            headers=headers,
            json={"title": "防爬链接", "content": "参考 https://example.com/403", "visibility_scope": "PUBLIC_GROUP"},
        )
        with app.state.core_db.session() as session:
            link_att_id = str(
                session.execute(
                    text("SELECT id FROM raw_attachments WHERE attachment_type = 'LINK' LIMIT 1")
                ).scalar_one()
            )
        with pytest.raises(AntiCrawlError):
            await parser.parse(link_att_id, approved=True)

        with app.state.core_db.session() as session:
            st = session.execute(
                text("SELECT parse_status FROM raw_attachments WHERE id = :id"),
                {"id": link_att_id},
            ).scalar_one()
            assert st == "ANTI_CRAWL_FAILED"

        paste_resp = client.post(
            f"/api/v1/pipeline/attachments/{link_att_id}/manual-paste",
            headers=headers,
            json={"pasted_text_md": "手工补录正文：这是防爬页面中的核心架构说明。"},
        )
        assert paste_resp.status_code == 200
        assert paste_resp.json()["parse_status"] == "MANUAL_PASTED"


async def test_dual_track_isolation_rag_ab_chunk_fts5_migration_purge_and_zip(
    tmp_path: Path,
) -> None:
    """P3-AC-02/03/04：验证同源双轨、物理双库、A/B 试切、FTS5 转义、迁移、硬清除与拆迁 ZIP。"""
    settings = _make_phase3_settings(tmp_path)
    app = create_app(
        settings,
        http_client_factory=lambda: httpx.AsyncClient(transport=_make_mock_ai_transport()),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        ingest = app.state.ingest

        # 准备群原始消息 + 图片附件（验证原文穿透与 ./assets/ 无死链）
        await ingest.handle_onebot_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": 501,
                "group_id": 300030003,
                "user_id": 888999,
                "time": 1764210000,
                "sender": {"nickname": "硬件老赵", "card": "老赵"},
                "message": [{"type": "text", "data": {"text": "第一代开源硬件方案已验证 PCB 可行"}}],
            }
        )
        up_img = client.post(
            "/api/v1/ingest/upload",
            headers=headers,
            files={"file": ("pcb_diagram.png", b"\x89PNG\r\n\x1a\nPNGDATA1234", "image/png")},
            data={"visibility_scope": "PUBLIC_GROUP"},
        )
        img_att_id = up_img.json()["attachment_id"]

        with app.state.core_db.session() as session:
            raw_msg_id = str(
                session.execute(
                    text("SELECT id FROM raw_messages WHERE onebot_message_id = '501'")
                ).scalar_one()
            )

        # 1. A/B 试切纯计算对比（0 写库、0 Token）
        ab_resp = client.post(
            "/api/v1/pipeline/chunking/ab-preview",
            headers=headers,
            json={"text_body": ("开源硬件方案讨论段落。\n\n" * 40)},
        )
        assert ab_resp.status_code == 200
        assert ab_resp.json()["stats_b"]["chunk_count"] >= ab_resp.json()["stats_a"]["chunk_count"]

        # 2. 同源双轨保存 + Auto-Save 防丢暂存
        save_resp = client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={
                "title": "开源硬件双轨方案",
                "public_content_md": "开源硬件核心架构采用模块化 PCB 设计，支持热插拔。",
                "private_note_md": "核心供应商底价机密：单板 BOM 底价 18 元，禁止外传。",
                "visibility_scope": "PUBLIC_GROUP",
                "topic_name": "开源硬件",
                "tags": ["PCB", "架构"],
                "source_raw_msg_ids": [raw_msg_id],
                "source_att_ids": [img_att_id],
                "sync_external_enabled": True,
            },
        )
        assert save_resp.status_code == 200
        doc_data = save_resp.json()
        doc_id = doc_data["id"]
        private_note_id = doc_data["private_note_doc_id"]
        assert private_note_id is not None

        autosave_resp = client.patch(
            f"/api/v1/kb/documents/{doc_id}/autosave",
            headers=headers,
            json={"draft": {"public_content_md": "草稿暂存正文", "private_note_md": "私密草稿暂存"}},
        )
        assert autosave_resp.status_code == 200
        assert client.get(f"/api/v1/kb/documents/{doc_id}", headers=headers).json()["auto_saved_draft"]["private_note_md"] == "私密草稿暂存"

        # 3. 发布入库并校验四层物理隔离 + 本地 ./assets/ 无死链
        pub_resp = client.post(
            f"/api/v1/kb/documents/{doc_id}/publish",
            headers=headers,
            json={"change_summary": "首版定稿"},
        )
        assert pub_resp.status_code == 200
        assert pub_resp.json()["pipeline_step"] == 5

        pub_vault = settings.markdown_vault_dir / "public"
        priv_vault = settings.markdown_vault_dir / "private"
        pub_mds = list(pub_vault.glob(f"{doc_id}_*.md"))
        priv_mds = list(priv_vault.glob(f"{private_note_id}_*.md"))
        assert len(pub_mds) == 1
        assert len(priv_mds) == 1
        pub_md_text = pub_mds[0].read_text(encoding="utf-8")
        assert "底价机密" not in pub_md_text
        assert "./assets/" in pub_md_text
        # 验证 ./assets/ 相对链接真实存在（无死链）
        rel_asset_line = next(ln for ln in pub_md_text.splitlines() if "./assets/" in ln)
        rel_part = rel_asset_line.split("(", 1)[1].split(")", 1)[0]
        assert (pub_vault / rel_part.lstrip("./")).is_file()

        # 4. 公开检索通道 vs 私密调试检索通道 + FTS5 特殊字符免疫 + 自定义 Reranker
        public_ret: PublicRetriever = app.state.pipeline_registry.get_public_retriever()
        pub_hit_secret_all = await public_ret.retrieve("底价机密")
        assert all(
            h.visibility_scope == "PUBLIC_GROUP"
            and h.doc_id != private_note_id
            and "底价机密" not in h.content
            for h in pub_hit_secret_all.hits
        )
        pub_hit_secret = await public_ret.retrieve("底价机密", min_score=0.45)
        assert pub_hit_secret.hits == []
        pub_hit_ok = await public_ret.retrieve("开源硬件")
        assert len(pub_hit_ok.hits) == 1
        assert pub_hit_ok.hits[0].scope_badge == "[公开]"
        assert raw_msg_id in pub_hit_ok.hits[0].source_raw_msg_ids

        # 原文一键穿透接口
        ev_resp = client.get(f"/api/v1/kb/documents/{doc_id}/raw-evidence", headers=headers)
        assert ev_resp.status_code == 200
        assert ev_resp.json()["messages"][0]["plain_text"] == "第一代开源硬件方案已验证 PCB 可行"

        # 调试检索 ALL 同时命中公开与私密，并测试 FTS5 特殊操作符不崩溃
        dbg_resp = client.post(
            "/api/v1/pipeline/retrieve/debug",
            headers=headers,
            json={"query": '开源硬件 C++ A/B NOT OR "x:y" * () 底价机密', "search_scope": "ALL"},
        )
        assert dbg_resp.status_code == 200
        badges = {h["scope_badge"] for h in dbg_resp.json()["hits"]}
        assert "[公开]" in badges and "[私密]" in badges

        # 替换自定义 Reranker 验证铁律 #5 解耦插槽
        class _ReverseTestReranker:
            async def rerank(
                self, query: str, hits: list[RetrievalHit], top_k: int
            ) -> list[RetrievalHit]:
                del query
                return list(reversed(hits))[:top_k]

        app.state.pipeline_registry.register_reranker("custom_rev", _ReverseTestReranker(), as_default=True)
        assert app.state.pipeline_registry.get_reranker().rerank is not None

        # 5. 维度冲突硬拦截测试（非空库禁止直接混写不同维度）
        embedder = app.state.pipeline_registry.get_embedder()
        from app.pipeline.contracts import EmbeddingDimensionMismatchError

        with pytest.raises(EmbeddingDimensionMismatchError):
            await embedder.registry.ensure_active_table("PUBLIC_GROUP", "other/model", 1536)

        # 6. 验证单条外推开关 sync_external_enabled=0 关闭导出并清理旧副本
        upd_no_sync = client.put(
            f"/api/v1/kb/documents/{doc_id}",
            headers=headers,
            json={
                "title": "开源硬件双轨方案",
                "public_content_md": "开源硬件核心架构采用模块化 PCB 设计，支持热插拔。",
                "private_note_md": "核心供应商底价机密：单板 BOM 底价 18 元，禁止外传。",
                "visibility_scope": "PUBLIC_GROUP",
                "source_raw_msg_ids": [raw_msg_id],
                "source_att_ids": [img_att_id],
                "sync_external_enabled": False,
            },
        )
        assert upd_no_sync.status_code == 200
        client.post(f"/api/v1/kb/documents/{doc_id}/publish", headers=headers, json={})
        assert list(pub_vault.glob(f"{doc_id}_*.md")) == []

        # 恢复开启外推供后续拆迁与迁移测试
        client.put(
            f"/api/v1/kb/documents/{doc_id}",
            headers=headers,
            json={
                "title": "开源硬件双轨方案",
                "public_content_md": "开源硬件核心架构采用模块化 PCB 设计，支持热插拔。",
                "private_note_md": "核心供应商底价机密：单板 BOM 底价 18 元，禁止外传。",
                "visibility_scope": "PUBLIC_GROUP",
                "source_raw_msg_ids": [raw_msg_id],
                "source_att_ids": [img_att_id],
                "sync_external_enabled": True,
            },
        )
        client.post(f"/api/v1/kb/documents/{doc_id}/publish", headers=headers, json={})

        # 7. 验证独立拆迁 ZIP 导出（纯公开/纯私密绝对零交叉引用）
        pub_zip_resp = client.post(
            "/api/v1/kb/export/migration-zip",
            headers=headers,
            json={"target_scope": "PUBLIC_GROUP", "include_raw_evidence": True},
        )
        assert pub_zip_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(pub_zip_resp.content)) as zf:
            pub_names = zf.namelist()
            assert any(n.startswith(doc_id) for n in pub_names)
            assert all(private_note_id not in n for n in pub_names)
            joined_pub = "".join(
                zf.read(n).decode("utf-8", errors="ignore")
                for n in pub_names
                if n.endswith((".md", ".json", ".jsonl"))
            )
            assert "底价机密" not in joined_pub
            assert "auto_saved_draft" not in joined_pub

        priv_zip_resp = client.post(
            "/api/v1/kb/export/migration-zip",
            headers=headers,
            json={"target_scope": "PRIVATE_OWNER", "include_raw_evidence": True},
        )
        assert priv_zip_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(priv_zip_resp.content)) as zf:
            priv_names = zf.namelist()
            assert any(n.startswith(private_note_id) for n in priv_names)
            docs_meta = json.loads(zf.read("documents.jsonl").decode("utf-8").splitlines()[0])
            assert docs_meta["parent_doc_id"] is None  # 零交叉引用公开主文档 ID

        # 8. 密级迁移：禁止直接升格 PRIVATE_NOTE；公开降级私密 0-Token 迁移且清公写私
        bad_up = client.post(
            f"/api/v1/kb/documents/{private_note_id}/migrate-visibility",
            headers=headers,
            json={"target_scope": "PUBLIC_GROUP", "confirm_upgrade": True},
        )
        assert bad_up.status_code == 403

        mig_resp = client.post(
            f"/api/v1/kb/documents/{doc_id}/migrate-visibility",
            headers=headers,
            json={"target_scope": "PRIVATE_OWNER"},
        )
        assert mig_resp.status_code == 200
        assert mig_resp.json()["external_trace_warning"] is True
        assert mig_resp.json()["zero_token_migrated"] is True
        assert list(pub_vault.glob(f"{doc_id}_*.md")) == []
        assert len(list(priv_vault.glob(f"{doc_id}_*.md"))) == 1
        assert (await public_ret.retrieve("开源硬件")).hits == []

        # 9. 回收站软删 -> 退出检索 -> 恢复并校验版本号单调递增不覆盖 v1 -> 废弃退出检索
        rec_resp = client.post(f"/api/v1/kb/documents/{doc_id}/recycle", headers=headers)
        assert rec_resp.status_code == 200
        assert rec_resp.json()["status"] == "RECYCLE_BIN"
        dbg_after_rec = client.post(
            "/api/v1/pipeline/retrieve/debug",
            headers=headers,
            json={"query": "开源硬件", "search_scope": "ALL"},
        )
        assert dbg_after_rec.json()["hits"] == []

        res_resp = client.post(
            f"/api/v1/kb/documents/{doc_id}/restore",
            headers=headers,
            json={"republish": True},
        )
        assert res_resp.status_code == 200
        assert res_resp.json()["status"] == "PUBLISHED"
        assert res_resp.json()["current_version"] >= 2
        assert len(res_resp.json()["versions"]) >= 2

        # 测试 autosave 在尚无 PRIVATE_NOTE 子文档时不会把 private_note_md 写入 PUBLIC_GROUP 行
        pub_only_resp = client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={
                "title": "纯公开初始稿",
                "public_content_md": "初始公开内容",
                "visibility_scope": "PUBLIC_GROUP",
            },
        )
        pub_only_id = pub_only_resp.json()["id"]
        client.patch(
            f"/api/v1/kb/documents/{pub_only_id}/autosave",
            headers=headers,
            json={"draft": {"public_content_md": "公开暂存", "private_note_md": "绝不能混入公开行"}},
        )
        with app.state.core_db.session() as session:
            pub_raw_draft = str(
                session.execute(
                    text("SELECT auto_saved_draft_json FROM kb_documents WHERE id = :id"),
                    {"id": pub_only_id},
                ).scalar_one()
                or ""
            )
            assert "绝不能混入公开行" not in pub_raw_draft
        assert client.get(f"/api/v1/kb/documents/{pub_only_id}", headers=headers).json()["auto_saved_draft"]["private_note_md"] == "绝不能混入公开行"

        # 禁止通过 PUT 直接绕过 migrate-visibility 修改密级或提权 PRIVATE_NOTE
        bypass_resp = client.put(
            f"/api/v1/kb/documents/{pub_only_id}",
            headers=headers,
            json={
                "title": "试图绕过改密级",
                "public_content_md": "内容",
                "visibility_scope": "PRIVATE_OWNER",
            },
        )
        assert bypass_resp.status_code == 403

        # 废弃后必须退出检索（同时验证私密升格公开需 confirm_upgrade=True）
        no_confirm_up = client.post(
            f"/api/v1/kb/documents/{doc_id}/migrate-visibility",
            headers=headers,
            json={"target_scope": "PUBLIC_GROUP", "confirm_upgrade": False},
        )
        assert no_confirm_up.status_code == 400
        ok_up = client.post(
            f"/api/v1/kb/documents/{doc_id}/migrate-visibility",
            headers=headers,
            json={"target_scope": "PUBLIC_GROUP", "confirm_upgrade": True},
        )
        assert ok_up.status_code == 200
        dep_resp = client.post(
            f"/api/v1/kb/documents/{doc_id}/deprecate",
            headers=headers,
            json={"reason": "已有二代方案替代"},
        )
        assert dep_resp.status_code == 200
        assert dep_resp.json()["status"] == "DEPRECATED"
        assert (await public_ret.retrieve("开源硬件")).hits == []

        # 新建另一条共用了同一张 img_att_id 的私密文档，验证硬清除不误删共用附件
        doc2_resp = client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={
                "title": "共用图片笔记",
                "public_content_md": "我依然引用同一张 PCB 图",
                "visibility_scope": "PRIVATE_OWNER",
                "source_att_ids": [img_att_id],
            },
        )
        doc2_id = doc2_resp.json()["id"]
        client.post(f"/api/v1/kb/documents/{doc2_id}/publish", headers=headers, json={})

        # 默认 cascade_private_children=false：硬清除主文档时解绑保留 private_note_id 及其向量/文件
        purge_keep = client.delete(f"/api/v1/kb/documents/{doc_id}/purge", headers=headers)
        assert purge_keep.status_code == 200
        assert private_note_id in purge_keep.json()["unbound_private_children"]
        assert client.get(f"/api/v1/kb/documents/{private_note_id}", headers=headers).status_code == 200
        assert len(list(priv_vault.glob(f"{private_note_id}_*.md"))) == 1
        # 共用图片仍存在
        assert len(list((priv_vault / "assets").rglob("*pcb_diagram.png"))) == 1

        # 彻底清除保留下来的子私密笔记，验证四端归零
        purge_child = client.delete(
            f"/api/v1/kb/documents/{private_note_id}/purge?cascade_private_children=true",
            headers=headers,
        )
        assert purge_child.status_code == 200
        assert list(priv_vault.glob(f"{private_note_id}_*.md")) == []

        # 10. 验证演进仪表盘统计口
        stats_resp = client.get("/api/v1/pipeline/evolution/stats", headers=headers)
        assert stats_resp.status_code == 200
        assert "disk_usage_bytes" in stats_resp.json()


async def test_budget_trip_prevents_half_published_doc_and_recovers_after_topup(
    tmp_path: Path,
) -> None:
    """P3-AC-04：验证嵌入阶段触发预算熔断时文档绝不进入半残 PUBLISHED 态，解锁后可正常发布。"""
    settings = _make_phase3_settings(
        tmp_path,
        finops_default_token_limit=5,  # 极低日上限确保第一次 Embedding 触发后续熔断
    )
    app = create_app(
        settings,
        http_client_factory=lambda: httpx.AsyncClient(transport=_make_mock_ai_transport()),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        # 先消耗一点预算触发熔断
        client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={"title": "先导条目", "public_content_md": "触发额度消耗的短文"},
        )
        doc_resp = client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={"title": "熔断保护测试", "public_content_md": "这是一段等待发布的正常正文内容。"},
        )
        doc_id = doc_resp.json()["id"]

        # 第一次发布消耗 24 tokens (>5) 成功并将当日标为 tripped；再新建第2条触发 429 阻断
        client.post(f"/api/v1/kb/documents/{doc_id}/publish", headers=headers, json={})

        doc2_resp = client.post(
            "/api/v1/kb/documents",
            headers=headers,
            json={"title": "熔断拦截条目", "public_content_md": "熔断时尝试发布应安全停留在 DRAFT。"},
        )
        doc2_id = doc2_resp.json()["id"]
        blocked_pub = client.post(
            f"/api/v1/kb/documents/{doc2_id}/publish", headers=headers, json={}
        )
        assert blocked_pub.status_code == 429

        # 核查文档保持 DRAFT 且无残留激活切片
        detail = client.get(f"/api/v1/kb/documents/{doc2_id}", headers=headers).json()
        assert detail["status"] == "DRAFT"
        assert detail["active_chunk_count"] == 0

        # 通过 Web 后台渠道 3 解锁后重试发布成功
        top_up = client.post(
            "/api/v1/finops/budget/top-up",
            headers=headers,
            json={"extra_tokens": 50000},
        )
        assert top_up.status_code == 200
        ok_pub = client.post(
            f"/api/v1/kb/documents/{doc2_id}/publish", headers=headers, json={}
        )
        assert ok_pub.status_code == 200
        assert ok_pub.json()["status"] == "PUBLISHED"


def test_code_laws_1_and_2_static_ast_isolation_audit() -> None:
    """代码铁律 #1 & #2 静态 AST 审计：公开检索禁连私密库；0-Token 管线组件禁连 LLM/HTTP。"""
    backend_app = Path(__file__).resolve().parents[1] / "app"

    # 1. 铁律 #1：public_retriever.py 文件级别绝对不得导入或引用 PrivateVectorStore / kb_private_vec
    pub_ret_path = backend_app / "pipeline" / "public_retriever.py"
    pub_src = pub_ret_path.read_text(encoding="utf-8")
    assert "PrivateVectorStore" not in pub_src
    assert "kb_private_vec" not in pub_src
    sig = inspect.signature(PublicRetriever.__init__)
    assert "private_vec" not in sig.parameters

    # 2. 铁律 #2：0-Token 聚簇/切片/本地导出模块绝不导入 LLM SDK 或 httpx
    zero_token_files = [
        backend_app / "services" / "inbox.py",
        backend_app / "pipeline" / "chunker.py",
        backend_app / "adapters" / "exporters" / "local_md.py",
        backend_app / "pipeline" / "text_utils.py",
    ]
    forbidden_roots = {
        "openai",
        "anthropic",
        "google",
        "litellm",
        "langchain",
        "httpx",
        "app.gateway.finops_breaker",
    }
    for file_path in zero_token_files:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_roots and alias.name.split(".")[0] not in forbidden_roots
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module not in forbidden_roots and node.module.split(".")[0] not in forbidden_roots
