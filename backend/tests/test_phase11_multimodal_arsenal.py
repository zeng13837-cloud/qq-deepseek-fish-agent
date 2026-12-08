"""Phase 11 自动化验收测试：六平台卡片解包与分级解析、长截图切图拼合、PPTX、分流规则与 GitHub MD 零遗漏引擎。"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
from sqlalchemy import text

from app.adapters.exporters.base import ExportDocumentPayload
from app.adapters.exporters.feishu_wiki import FeishuDocxRenderer
from app.adapters.exporters.local_md import render_markdown_document
from app.config import Settings
from app.main import create_app
from app.pipeline.card_unpacker import unpack_json_card
from app.pipeline.github_md_parser import parse_github_markdown
from app.pipeline.parser import MultimodalParser, merge_long_screenshot_texts

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _make_p11_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = _PROJECT_ROOT / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase11Password!2026",
        "jwt_secret_key": "11223344556677889900aabbccddeeff11223344556677889900aabbccddeeff",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase11-ws-token",
        "siliconflow_api_key": "sk-sf-p11-secret-1122",
        "deepseek_api_key": "sk-ds-p11-secret-3344",
        "zhipu_api_key": "zp-p11-secret-5566",
        "finops_default_amount_limit_cny": 5.0,
        "finops_default_token_limit": 300_000,
        "finops_retry_backoff_sec": 0.0,
        "feishu_enabled": False,
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase11Password!2026"},
    )
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_phase11_ast_zero_token_and_26_tables_invariant(tmp_path: Path) -> None:
    """严守 V2 扩展代码铁律 #2/#5 与 26 张业务表零 DDL 变动。"""
    app_dir = _PROJECT_ROOT / "backend" / "app"
    forbidden = {"openai", "anthropic", "google", "httpx", "requests", "aiohttp"}
    for rel in (
        "pipeline/card_unpacker.py",
        "pipeline/github_md_parser.py",
        "pipeline/platform_extractors.py",
    ):
        tree = ast.parse((app_dir / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{rel}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{rel}: {node.module}"

    # 路由层严禁硬编码外部平台实现或直接导入 httpx
    for rel in ("api/github_arsenal.py", "api/pipeline.py"):
        tree = ast.parse((app_dir / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "httpx"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "platform_extractors" not in node.module
                assert node.module.split(".")[0] != "httpx"

    app = create_app(settings=_make_p11_settings(tmp_path))
    with TestClient(app) as client:
        headers = _login_headers(client)
        info = client.get("/api/v1/system/info", headers=headers).json()
        biz_tables = [t for t in info["databases"]["core"]["tables"] if t != "alembic_version"]
        assert len(biz_tables) == 26
        reg = client.get("/api/v1/pipeline/registry", headers=headers).json()
        assert set(reg["platform_extractors"]) >= {
            "wechat_mp",
            "toutiao",
            "zhihu",
            "tieba",
            "douyin",
            "xiaohongshu",
            "generic",
        }


async def test_phase11_six_platform_cards_and_graded_parser_with_safe_fallback(tmp_path: Path) -> None:
    """验证六大平台 0-Token QQ 卡片解包、分级正文抽取及登录墙/403 无损降级（严禁绕过反爬）。"""
    # 1. 六平台卡片 0-Token 解包验证
    sample_cards = [
        (
            "wechat_mp",
            {
                "app": "com.tencent.structmsg",
                "meta": {
                    "news": {
                        "tag": "微信公众平台",
                        "title": "本地知识库架构演进",
                        "desc": "物理双库隔离实践",
                        "jumpUrl": "https://mp.weixin.qq.com/s/test123?chksm=abc&utm_source=qq",
                        "preview": "https://mmbiz.qpic.cn/cover.jpg",
                    }
                },
            },
        ),
        (
            "toutiao",
            {
                "app": "com.tencent.structmsg",
                "meta": {
                    "news": {
                        "tag": "今日头条",
                        "title": "AI 企业化落地成本剖析",
                        "desc": "真实 TCO 复盘",
                        "jumpUrl": "https://www.toutiao.com/article/740001/?tt_from=qq",
                    }
                },
            },
        ),
        (
            "zhihu",
            {
                "app": "com.tencent.miniapp_01",
                "meta": {
                    "detail_1": {
                        "title": "知乎",
                        "desc": "如何评估 SQLite FTS5 在中文场景的精度？",
                        "qqdocurl": "https://zhuanlan.zhihu.com/p/68001?utm_source=qq",
                    }
                },
            },
        ),
        (
            "tieba",
            {
                "app": "com.tencent.structmsg",
                "meta": {
                    "news": {
                        "tag": "百度贴吧",
                        "title": "开源硬件讨论帖",
                        "desc": "PCB 散热设计经验",
                        "jumpUrl": "https://tieba.baidu.com/p/890012",
                    }
                },
            },
        ),
        (
            "douyin",
            {
                "app": "com.tencent.miniapp_01",
                "meta": {
                    "detail_1": {
                        "title": "抖音",
                        "desc": "三分钟看懂本地大模型量化部署 #AI #Ollama",
                        "qqdocurl": "https://www.douyin.com/video/739911?u_code=xyz",
                    }
                },
            },
        ),
        (
            "xiaohongshu",
            {
                "app": "com.tencent.miniapp_01",
                "meta": {
                    "detail_1": {
                        "title": "小红书",
                        "desc": "独立开发者高效工具箱清单",
                        "qqdocurl": "https://www.xiaohongshu.com/explore/661122?xsec_token=secret&xsec_source=app",
                    }
                },
            },
        ),
    ]
    for expected_plat, card_dict in sample_cards:
        unpacked = unpack_json_card(card_dict)
        assert unpacked is not None
        assert unpacked["platform"] == expected_plat
        assert "utm_source" not in unpacked["normalized_url"]
        assert "xsec_token" not in unpacked["normalized_url"]
        assert "tt_from" not in unpacked["normalized_url"]

    # 2. 分级网页解析与防爬/登录墙 403 立即无损降级
    wechat_html = """
    <html><head><title>本地知识库实战</title>
    <meta property="og:title" content="本地知识库实战"/>
    <meta name="author" content="架构师小鱼"/></head>
    <body><div id="js_content"><p>物理双向量库隔离能够从底层避免群聊问答泄露主人私密笔记。</p>
    <p>本文详细对比了 SQLite FTS5 与 sqlite-vec 在低内存容器中的混合检索表现。</p>
    <p>点击上方蓝字</p></div><div class="rich_media_tool">阅读原文</div></body></html>
    """
    douyin_html = """
    <html><head>
    <meta property="og:title" content="开源 Agent 实战演示 #Agent #Python"/>
    <meta property="og:description" content="分享一条本地部署 Agent 工作流的真实踩坑记录，附带完整步骤与资源清单 #本地部署"/>
    <meta property="og:image" content="https://cdn.example.com/dy-cover.jpg"/>
    </head><body></body></html>
    """
    xhs_login_wall_html = """
    <html><head><title>小红书</title></head>
    <body><div>扫码登录 /website-login/ 登录探索更多</div></body></html>
    """

    fetch_calls = {"tieba_403": 0}

    def _web_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "mp.weixin.qq.com" in u:
            return httpx.Response(200, text=wechat_html)
        if "douyin.com" in u:
            return httpx.Response(200, text=douyin_html)
        if "xiaohongshu.com" in u:
            return httpx.Response(200, text=xhs_login_wall_html)
        if "tieba.baidu.com" in u:
            fetch_calls["tieba_403"] += 1
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(404, text="Not Found")

    app = create_app(
        settings=_make_p11_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(_web_handler)),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        ingest = app.state.ingest
        parser = app.state.pipeline_registry.get_parser()
        parser._url_fetcher._dns_resolver = lambda host, port, **_kw: [
            (2, 1, 6, "", ("93.184.216.34", port))
        ]

        # 注入 4 条不同平台消息（全部 0-Token）
        for idx, (plat, card) in enumerate(
            [sample_cards[0], sample_cards[4], sample_cards[5], sample_cards[3]], start=1
        ):
            res = await ingest.handle_onebot_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": f"m_plat_{idx}",
                    "group_id": "300030003",
                    "user_id": "555666",
                    "time": 1764900000 + idx,
                    "message": [{"type": "json", "data": {"data": json.dumps(card, ensure_ascii=False)}}],
                }
            )
            assert res["accepted"] is True

        with app.state.core_db.session() as session:
            atts = session.execute(
                text("SELECT id, normalized_url FROM raw_attachments ORDER BY created_at ASC")
            ).mappings().all()
        att_by_plat = {}
        for a in atts:
            nu = str(a["normalized_url"] or "")
            if "mp.weixin" in nu:
                att_by_plat["wechat"] = a["id"]
            elif "douyin" in nu:
                att_by_plat["douyin"] = a["id"]
            elif "xiaohongshu" in nu:
                att_by_plat["xhs"] = a["id"]
            elif "tieba" in nu:
                att_by_plat["tieba"] = a["id"]

        # 公众号成功抽正文并过滤导流词
        r_wx = client.post(
            f"/api/v1/pipeline/attachments/{att_by_plat['wechat']}/parse",
            json={"approved": True},
            headers=headers,
        )
        assert r_wx.status_code == 200
        wx_body = r_wx.json()
        assert wx_body["metadata"]["platform"] == "wechat_mp"
        assert "物理双向量库隔离" in wx_body["extracted_text_md"]
        assert "点击上方蓝字" not in wx_body["extracted_text_md"]

        # 抖音分级模式提取分享文案、标签、封面
        r_dy = client.post(
            f"/api/v1/pipeline/attachments/{att_by_plat['douyin']}/parse",
            json={"approved": True},
            headers=headers,
        )
        assert r_dy.status_code == 200
        dy_body = r_dy.json()
        assert dy_body["metadata"]["platform"] == "douyin"
        assert "Agent" in dy_body["extracted_text_md"]
        assert "dy-cover.jpg" in dy_body["extracted_text_md"]

        # 小红书登录墙与贴吧 403 立即无损降级 ANTI_CRAWL_FAILED（不循环重试、不绕过）
        r_xhs = client.post(
            f"/api/v1/pipeline/attachments/{att_by_plat['xhs']}/parse",
            json={"approved": True},
            headers=headers,
        )
        assert r_xhs.status_code == 422
        r_tb = client.post(
            f"/api/v1/pipeline/attachments/{att_by_plat['tieba']}/parse",
            json={"approved": True},
            headers=headers,
        )
        assert r_tb.status_code == 422
        assert fetch_calls["tieba_403"] == 1  # 严禁 403 重试循环

        # 验证保留原有卡片摘要，且支持手工粘贴无损补录
        with app.state.core_db.session() as session:
            xhs_row = session.execute(
                text("SELECT parse_status, extracted_text_md FROM raw_attachments WHERE id = :id"),
                {"id": att_by_plat["xhs"]},
            ).mappings().first()
        assert xhs_row["parse_status"] == "ANTI_CRAWL_FAILED"
        assert "独立开发者高效工具箱清单" in str(xhs_row["extracted_text_md"])

        r_paste = client.post(
            f"/api/v1/pipeline/attachments/{att_by_plat['xhs']}/manual-paste",
            json={"pasted_text_md": "# 小红书手工补录\n\n已补全完整工具箱正文。"},
            headers=headers,
        )
        assert r_paste.status_code == 200
        assert r_paste.json()["parse_status"] == "MANUAL_PASTED"


async def test_phase11_pptx_and_long_screenshot_overlap_merge_and_memory_warning(tmp_path: Path) -> None:
    """验证 .pptx 本地解析、Pillow 长截图 0-Token 重叠分段拼合去重及 <4GB 宿主机内存预警。"""
    # 准备真实 .pptx 文件
    pptx_path = tmp_path / "demo_deck.pptx"
    prs = Presentation()
    slide1 = prs.slides.add_slide(prs.slide_layouts[1])
    slide1.shapes.title.text = "大肥鱼 V2.0 架构汇报"
    slide1.placeholders[1].text = "支持多群隔离与兵器库沉淀"
    slide1.notes_slide.notes_text_frame.text = "强调 26 张表零 DDL 约束"
    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "成本对比"
    tbl = slide2.shapes.add_table(2, 2, 100, 100, 3000000, 1000000).table
    tbl.cell(0, 0).text = "方案"
    tbl.cell(0, 1).text = "月成本"
    tbl.cell(1, 0).text = "本地优先"
    tbl.cell(1, 1).text = "极低"
    prs.save(str(pptx_path))

    # 准备真实长截图 PNG (600 x 3200 px)
    long_img_path = tmp_path / "long_chat.png"
    im = Image.new("RGB", (600, 3200), color=(248, 246, 255))
    im.save(str(long_img_path), format="PNG")

    vlm_call_count = {"n": 0}
    segment_outputs = [
        "第1段开头：项目需求评审纪要\n核心结论A：启用双轨物理隔离\n接缝重叠行：保留 18% 重叠防切字",
        "接缝重叠行：保留 18% 重叠防切字\n第2段正文：完善开源项目兵器库\n接缝重叠行2：分批断点续传",
        "接缝重叠行2：分批断点续传\n第3段结尾：完成双环境回归验收",
    ]

    def _vlm_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/chat/completions"):
            idx = vlm_call_count["n"]
            vlm_call_count["n"] += 1
            text_out = segment_outputs[idx] if idx < len(segment_outputs) else f"第{idx + 1}段补充内容"
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": text_out}}],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 80, "total_tokens": 980},
                },
            )
        return httpx.Response(404)

    app = create_app(
        settings=_make_p11_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(_vlm_handler)),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 上传 .pptx 并估算/解析
        with pptx_path.open("rb") as fp:
            up_pptx = client.post(
                "/api/v1/ingest/upload",
                files={"file": ("demo_deck.pptx", fp, "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
                data={"visibility_scope": "PRIVATE_OWNER"},
                headers=headers,
            )
        assert up_pptx.status_code == 200
        pptx_att_id = up_pptx.json()["attachment_id"]
        est_pptx = client.post(
            f"/api/v1/pipeline/attachments/{pptx_att_id}/estimate", headers=headers
        ).json()
        assert est_pptx["parser_kind"] == "pptx"
        assert est_pptx["requires_vlm"] is False
        parsed_pptx = client.post(
            f"/api/v1/pipeline/attachments/{pptx_att_id}/parse",
            json={"approved": True},
            headers=headers,
        ).json()
        assert "大肥鱼 V2.0 架构汇报" in parsed_pptx["extracted_text_md"]
        assert "强调 26 张表零 DDL 约束" in parsed_pptx["extracted_text_md"]
        assert "| 方案 | 月成本 |" in parsed_pptx["extracted_text_md"]

        # 上传长截图验证切图估算、本地重叠切图拼合去重与内存预警
        with long_img_path.open("rb") as fp:
            up_img = client.post(
                "/api/v1/ingest/upload",
                files={"file": ("long_chat.png", fp, "image/png")},
                data={"visibility_scope": "PRIVATE_OWNER"},
                headers=headers,
            )
        assert up_img.status_code == 200
        img_att_id = up_img.json()["attachment_id"]

        est_img = client.post(
            f"/api/v1/pipeline/attachments/{img_att_id}/estimate", headers=headers
        ).json()
        assert est_img["is_long_screenshot"] is True
        assert est_img["segment_count"] >= 3
        assert est_img["estimated_tokens"] == est_img["segment_count"] * 1400
        assert "切分" in est_img["warning"]

        parsed_img = client.post(
            f"/api/v1/pipeline/attachments/{img_att_id}/parse",
            json={"approved": True},
            headers=headers,
        ).json()
        assert parsed_img["metadata"]["is_long_screenshot"] is True
        assert parsed_img["metadata"]["segment_count"] >= 3
        assert parsed_img["metadata"]["deduped_seam_lines"] >= 2
        assert parsed_img["extracted_text_md"].count("保留 18% 重叠防切字") == 1
        assert "完成双环境回归验收" in parsed_img["extracted_text_md"]

        # 验证纯拼合函数边界去重
        merged_plain, dedup_n = merge_long_screenshot_texts(segment_outputs)
        assert dedup_n == 2
        assert merged_plain.count("接缝重叠行2") == 1

        # 验证本地 Ollama VLM 且宿主机可用内存 < 4GB 时发出预警
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE model_providers SET base_url = 'http://host.docker.internal:11434/v1', "
                    "api_key_env_var = 'OLLAMA_API_KEY' WHERE id = 'prov_zhipu_vlm'"
                )
            )
        low_mem_parser = MultimodalParser(
            core_db=app.state.core_db,
            settings=app.state.settings,
            finops=app.state.finops,
            memory_probe=lambda: 2.35,
        )
        low_mem_est = low_mem_parser.estimate(img_att_id)
        assert "2.35GB" in low_mem_est.host_memory_warning
        assert "4.0GB" in low_mem_est.host_memory_warning


def test_phase11_ingest_rules_manual_vs_half_auto_and_trace(tmp_path: Path) -> None:
    """验证可定制白盒手动 / 轻内容半自动分流规则，且半自动保留可解剖处理轨迹。"""

    def _screen_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "今日头条AI资讯速览要点",
                                        "topic": "行业资讯",
                                        "tags": ["toutiao", "AI"],
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 60, "completion_tokens": 30, "total_tokens": 90},
                },
            )
        return httpx.Response(404)

    app = create_app(
        settings=_make_p11_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(_screen_handler)),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 配置分流规则：头条链接走低成本半自动，其余默认白盒学习手动
        r_upd = client.put(
            "/api/v1/pipeline/ingest-rules",
            json={
                "default_channel": "MANUAL_WHITEBOX",
                "half_auto_prefer_free_model": True,
                "rules": [
                    {
                        "name": "今日头条轻资讯半自动",
                        "enabled": True,
                        "platforms": ["toutiao"],
                        "content_types": ["LINK"],
                        "action": "LOW_COST_HALF_AUTO",
                    }
                ],
            },
            headers=headers,
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["rules"][0]["action"] == "LOW_COST_HALF_AUTO"

        # 写入两条原始消息：1条头条链接，1条普通深度讨论
        ingest = app.state.ingest
        m_light = ingest.ingest_message_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": "m_rule_1",
                "group_id": "300030003",
                "user_id": "555666",
                "time": 1764900100,
                "message": "分享一条新闻 https://www.toutiao.com/article/74112233/",
            },
            schedule_downloads=False,
        )
        m_deep = ingest.ingest_message_event(
            {
                "post_type": "message",
                "message_type": "group",
                "message_id": "m_rule_2",
                "group_id": "300030003",
                "user_id": "555666",
                "time": 1764900105,
                "message": "关于核心架构状态机并发锁的深度重构思考",
            },
            schedule_downloads=False,
        )

        res_half = client.post(
            "/api/v1/pipeline/ingest-rules/half-auto-screen",
            json={"raw_msg_ids": [m_light["raw_message_id"], m_deep["raw_message_id"]]},
            headers=headers,
        )
        assert res_half.status_code == 200
        body = res_half.json()
        assert body["processed_count"] == 1
        assert body["skipped_manual_count"] == 1
        assert m_deep["raw_message_id"] in body["skipped_manual_ids"]

        # 检验事后可解剖轨迹
        tr = client.get(
            f"/api/v1/pipeline/messages/{m_light['raw_message_id']}/trace", headers=headers
        ).json()
        assert tr["processing_mode"] == "LOW_COST_HALF_AUTO"
        assert tr["evaluated_channel"] == "LOW_COST_HALF_AUTO"
        assert [s["step"] for s in tr["trace"]] == ["rule_routing", "economy_llm_summary"]
        assert "[半自动待核]" in tr["suggestion"]["summary"]


def test_phase11_github_md_zero_omission_resume_merge_qq_and_export(tmp_path: Path) -> None:
    """验证 GitHub MD 0-Token 双层计数、无链告警、断点续传、重复增量合并（不覆写私密批注）、QQ 渠道与导出。"""
    sample_md = """
# 2026 AI 工程开源推荐清单

## Web 与编排框架
### 1. [FastAPI](https://github.com/tiangolo/fastapi)
- 核心用途：高性能 Python API 服务框架 #Python #FastAPI
- 场景：后端微服务

### 2. LocalFlowStudio
自主研发的本地工作流编排器（暂无公开 GitHub 链接，待核对地址）。

## 数据与向量引擎
- **[DuckDB](https://github.com/duckdb/duckdb)**：嵌入式分析数据库 `SQL` `Python`
- **SecretInternalRag**：团队内部离线检索实验原型（无标准外链）

| 项目名 | 仓库地址 | 核心价值 |
| --- | --- | --- |
| LangGraph | https://github.com/langchain-ai/langgraph | 状态机多智能体编排 |

另外顺便看下段落里提到的 https://github.com/chroma-core/chroma 轻量向量库。
"""
    # 1. 纯 0-Token 双层交叉计数断言（零遗漏包含无链项与段落兜底 URL）
    preview = parse_github_markdown(sample_md)
    assert preview["expected_count"] == 6
    assert preview["missing_url_count"] == 2
    assert preview["traffic_light"] == "AMBER"
    keys = {it["canonical_repo_key"] for it in preview["items"]}
    assert "github.com/tiangolo/fastapi" in keys
    assert "github.com/duckdb/duckdb" in keys
    assert "github.com/langchain-ai/langgraph" in keys
    assert "github.com/chroma-core/chroma" in keys

    llm_calls = {"n": 0, "fail_on_second": True}

    def _arsenal_llm_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/chat/completions"):
            llm_calls["n"] += 1
            if llm_calls["fail_on_second"] and llm_calls["n"] >= 2:
                return httpx.Response(429, json={"error": {"message": "429 simulated mid-batch limit"}})
            payload = json.loads(request.content.decode("utf-8"))
            batch = json.loads(payload["messages"][-1]["content"])
            enriched = [
                {
                    "index": item["index"],
                    "core_purpose": f"AI提炼：{item['repo_name']}",
                    "use_cases": ["工程底座"],
                    "tech_stack": ["Python"],
                    "value_rating": "HIGH",
                }
                for item in batch
            ]
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(enriched, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                },
            )
        if str(request.url).endswith("/embeddings"):
            payload = json.loads(request.content.decode("utf-8"))
            inputs = payload["input"]
            return httpx.Response(
                200,
                json={
                    "data": [{"index": i, "embedding": [0.2] * 8} for i in range(len(inputs))],
                    "usage": {"prompt_tokens": 20, "total_tokens": 20},
                },
            )
        return httpx.Response(404)

    app = create_app(
        settings=_make_p11_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(_arsenal_llm_handler)),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 创建分批导入任务（batch_size=3，共 2 批），先验证默认密级切换与单条同源私密批注
        created = client.post(
            "/api/v1/arsenal/import/from-text",
            json={
                "md_text": sample_md,
                "default_visibility_scope": "PRIVATE_OWNER",
                "batch_size": 3,
                "use_llm": True,
                "fallback_zero_token_on_error": False,
            },
            headers=headers,
        ).json()
        job_id = created["job_id"]
        assert created["expected_count"] == 6

        # 显眼切换默认密级为 PUBLIC_GROUP，并为第一条 fastapi 写入同源私密批注
        toggled = client.patch(
            f"/api/v1/arsenal/jobs/{job_id}/options",
            json={
                "default_visibility_scope": "PUBLIC_GROUP",
                "item_overrides": [
                    {"index": 0, "private_note_md": "主人绝密选型批注：仅内部核心项目使用 FastAPI"}
                ],
            },
            headers=headers,
        ).json()
        assert toggled["default_visibility_scope"] == "PUBLIC_GROUP"

        # 跑第 1 批成功、第 2 批遭遇模拟 429 断流暂停（验证断点保留第 1 批进度）
        paused = client.post(
            f"/api/v1/arsenal/jobs/{job_id}/run",
            json={},
            headers=headers,
        ).json()
        assert paused["status"] == "FAILED"
        assert paused["extracted_count"] == 3
        assert paused["missing_count"] == 3

        # 解除限流后断点续传剩余 3 项（验证第 1 批不重复创建，最终 6 / 6 遗漏 0 项）
        llm_calls["fail_on_second"] = False
        resumed = client.post(
            f"/api/v1/arsenal/jobs/{job_id}/run",
            json={},
            headers=headers,
        ).json()
        assert resumed["status"] == "SUCCEEDED"
        assert resumed["extracted_count"] == 6
        assert resumed["missing_count"] == 0
        assert resumed["coverage_label"] == "已提取 6 / 6 项，遗漏 0 项"

        repos = client.get("/api/v1/arsenal/repos?visibility_scope=PUBLIC_GROUP", headers=headers).json()
        assert repos["count"] == 6
        fastapi_doc = next(r for r in repos["items"] if r["canonical_repo_key"] == "github.com/tiangolo/fastapi")
        fastapi_doc_id = fastapi_doc["doc_id"]

        # 确认 PRIVATE_NOTE 子文档已物理隔离生成，且公开库中不含私密批注
        detail_before = client.get(f"/api/v1/kb/documents/{fastapi_doc_id}", headers=headers).json()
        assert "主人绝密选型批注" in detail_before["private_note_md"]
        assert "主人绝密选型批注" not in detail_before["public_content_md"]

        # 第二次投喂含重复仓库 https://github.com/tiangolo/fastapi 的新 MD -> 增量合并且不覆写私密批注
        dup_md = "- **[FastAPI](https://github.com/tiangolo/fastapi?utm_source=weekly)**：新增 #AsyncIO 生态实践场景"
        dup_job = client.post(
            "/api/v1/arsenal/import/from-text",
            json={
                "md_text": dup_md,
                "default_visibility_scope": "PUBLIC_GROUP",
                "use_llm": False,
            },
            headers=headers,
        ).json()
        dup_run = client.post(
            f"/api/v1/arsenal/jobs/{dup_job['job_id']}/run",
            json={},
            headers=headers,
        ).json()
        assert dup_run["merged_count"] == 1
        assert dup_run["created_count"] == 0

        detail_after = client.get(f"/api/v1/kb/documents/{fastapi_doc_id}", headers=headers).json()
        assert "主人绝密选型批注：仅内部核心项目使用 FastAPI" in detail_after["private_note_md"]
        assert "AsyncIO" in detail_after["tags"]

        # 发布与双适配器单向导出验证（Local Markdown Frontmatter + 飞书 Docx 渲染）
        pub_res = client.post(f"/api/v1/arsenal/repos/{fastapi_doc_id}/publish", headers=headers)
        assert pub_res.status_code == 200
        vault_pub = tmp_path / "data" / "markdown_vault" / "public"
        md_files = list(vault_pub.glob(f"{fastapi_doc_id}_*.md"))
        assert len(md_files) == 1
        exported_txt = md_files[0].read_text(encoding="utf-8")
        assert "sub_kind: GITHUB_REPO" in exported_txt
        assert "https://github.com/tiangolo/fastapi" in exported_txt

        # 验证 FeishuDocxRenderer 兼容 GITHUB_REPO 结构块
        feishu_blocks = FeishuDocxRenderer.render_blocks(
            ExportDocumentPayload(
                doc_id=fastapi_doc_id,
                visibility_scope="PUBLIC_GROUP",
                doc_kind="DOC_ARCHIVE",
                title=detail_after["title"],
                content_md=detail_after["public_content_md"],
                topic_name="开源项目兵器库",
                tags=detail_after["tags"],
                maturity_status="EMERGING",
                proposer_name="主人",
                source_raw_msg_ids=[],
                source_att_ids=[],
                dynamic_metadata=detail_after["dynamic_metadata"],
                sync_external_enabled=True,
                phase="INCUBATION",
                status="PUBLISHED",
                created_at=detail_after["created_at"],
                updated_at=detail_after["updated_at"],
            )
        )
        blocks_dump = json.dumps(feishu_blocks, ensure_ascii=False)
        assert "开源项目兵器库" in blocks_dump
        assert "https://github.com/tiangolo/fastapi" in blocks_dump

        # QQ 私聊 /开源 指令 0-Token 全渠道投喂触发验证
        ob_sent: list[tuple[str, dict[str, Any]]] = []

        async def _fake_ob(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            ob_sent.append((action, params))
            return {"status": "ok"}

        app.state.onebot.connected = True
        app.state.onebot.call_api = _fake_ob  # type: ignore[method-assign]

        calls_before_qq = llm_calls["n"]
        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_priv_arsenal_1",
                    "user_id": "200020002",
                    "sender": {"nickname": "主人"},
                    "message": "/开源 - **[Ruff](https://github.com/astral-sh/ruff)**：极速 Python 代码检查器",
                }
            )
        )
        assert llm_calls["n"] == calls_before_qq  # QQ /开源 建任务严格 0-Token
        assert any("已 0-Token 创建 GitHub 开源清单导入任务" in str(p) for _, p in ob_sent)

        # 验证 LocalMarkdown render_markdown_document 保留普通文档与 GITHUB_REPO
        plain_rendered = render_markdown_document(
            ExportDocumentPayload(
                doc_id="doc_x",
                visibility_scope="PUBLIC_GROUP",
                doc_kind="INSIGHT_CARD",
                title="普通灵感",
                content_md="正文",
                topic_name="",
                tags=[],
                maturity_status="EMERGING",
                proposer_name="主人",
                source_raw_msg_ids=[],
                source_att_ids=[],
                dynamic_metadata={},
                sync_external_enabled=True,
                phase="INCUBATION",
                status="PUBLISHED",
                created_at="2026-12-05T14:00:00+08:00",
                updated_at="2026-12-05T14:00:00+08:00",
            ),
            "正文",
            [],
        )
        assert "sub_kind" not in plain_rendered
