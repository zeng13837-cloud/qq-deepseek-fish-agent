"""Phase 15（v2.0.0-p15-insights-qzone）每周三层商情洞察、6维商业库与按需 QQ 空间验收测试。"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.main import create_app
from app.services.weekly_insight import SafeUrlFetcher
from tests.test_phase8_feishu_wiki import FeishuWikiMemoryServer


def _make_phase15_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase15Password!2026",
        "jwt_secret_key": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase15-ws-token",
        "siliconflow_api_key": "sk-sf-p15-secret",
        "deepseek_api_key": "sk-ds-p15-secret",
        "zhipu_api_key": "zp-p15-secret",
        "backup_llm_api_key": "sk-bk-p15-secret",
        "enable_scheduler": False,
        "feishu_enabled": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase15Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_phase15_contracts_26_tables_and_static_assets(tmp_path: Path) -> None:
    """验证 Phase 15 前后端 OpenAPI 路由契约、26 表零 DDL 与静态编译产物包含洞察及多源选材。"""
    repo_root = Path(__file__).resolve().parents[2]
    app = create_app(settings=_make_phase15_settings(tmp_path))

    openapi_paths = list(app.openapi().get("paths", {}).keys())
    param_pat = re.compile(r"\{[^}]+\}")
    route_regexes: list[re.Pattern[str]] = [
        re.compile("^" + param_pat.sub(r"[^/]+", p) + "$") for p in openapi_paths
    ]
    fe_api_dir = repo_root / "frontend" / "src" / "api"
    if fe_api_dir.is_dir():
        for api_file in ("insights.ts", "qzone.ts"):
            src = (fe_api_dir / api_file).read_text(encoding="utf-8").replace("${qs}", "")
            for match in re.findall(r'["`](/api/v1/[^"`?]+)', src):
                normalized = re.sub(r"\$\{[^}]+\}", "placeholder", match)
                assert any(rx.match(normalized) for rx in route_regexes), (
                    f"{api_file} 引用的接口路径 {match} 未在 FastAPI 注册"
                )

    js_files = list((repo_root / "backend" / "static" / "assets").glob("*.js"))
    assert js_files, "backend/static/assets 缺少构建产物"
    js_bundle = "\n".join(f.read_text(encoding="utf-8") for f in js_files)
    assert "/api/v1/insights/reports" in js_bundle
    assert "/api/v1/qzone/materials" in js_bundle

    with TestClient(app) as client:
        headers = _login_headers(client)
        info = client.get("/api/v1/system/info", headers=headers)
        assert info.status_code == 200
        tables = info.json()["databases"]["core"]["tables"]
        biz_tables = [t for t in tables if t != "alembic_version"]
        assert len(biz_tables) == 26
        spa = client.get("/insights")
        assert spa.status_code == 200 and "text/html" in spa.headers.get("content-type", "")


def test_phase15_weekly_insight_anti_cocoon_and_degradation(tmp_path: Path) -> None:
    """验证空池 0-Token 跳过、RSS 单源异常降级、内生复盘、50/30/20 反茧房锁与连榜疲劳衰减。"""
    srv = FeishuWikiMemoryServer()
    base_transport = srv.transport()
    chat_calls = {"count": 0}

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>测试合规商业源</title>
    <item>
      <title>头条热议：轻量化客服 RAG 半年真实 ROI 复盘</title>
      <link>https://news.example.com/rag-roi</link>
      <description>实测每月 API 开销 80 元，节省 1.5 人工工时。</description>
      <pubDate>2026-12-04</pubDate>
    </item>
  </channel>
</rss>"""

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if request.url.path.endswith("/embeddings"):
            return base_transport.handle_request(request)
        if "good-rss.example.com" in url_str:
            return httpx.Response(200, text=rss_xml)
        if "broken-rss.example.com" in url_str:
            return httpx.Response(403, text="Anti-crawl forbidden")
        if request.url.path.endswith("/chat/completions"):
            chat_calls["count"] += 1
            # 故意返回偏科的 6 条精准命中 + 0 条盲区/惊喜，校验服务端强执行 50/30/20 反茧房锁
            payload = {
                "endogenous_takeaway": "本周群内聚焦轻量 Agent 与开源工具链落地，存在数据清洗成本盲区。",
                "demand_radar": [
                    {
                        "title": f"精准热议话题 #{i}",
                        "topic": "AI商业落地",
                        "why_important": "高度匹配当前关注领域",
                        "bucket": "PRECISION_HIT",
                        "url": f"https://news.example.com/prec/{i}",
                    }
                    for i in range(1, 7)
                ],
                "biz_cases": [
                    {
                        "title": "某跨境电商智能客服降本实测（A级官方披露）",
                        "topic_name": "AI商业落地",
                        "source_url": "https://ir.example.com/report",
                        "published_at": "2026-11-20",
                        "credibility_grade": "A",
                        "cross_sources": ["https://ir.example.com/report", "https://tech.example.com/audit"],
                        "exaggerated_flag": False,
                        "is_counter_sample": False,
                        "industry_baseline": {"industry": "跨境电商", "pain_baseline": "多语种售后响应慢"},
                        "tech_solution": {"architecture": "FAQ + 小模型分类路由", "deployment": "混合云"},
                        "tco": {"initial_cost": "¥2万", "monthly_cost": "¥350"},
                        "roi_profit": {"cost_reduction": "42%", "payback": "2.5个月"},
                        "pitfalls": {"blockers": "需严格人工复核退款金额"},
                    }
                ],
            }
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 90, "total_tokens": 210},
                },
            )
        return httpx.Response(404, json={"error": "unmocked"})

    def client_factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler))

    app = create_app(
        settings=_make_phase15_settings(tmp_path),
        http_client_factory=client_factory,
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        app.state.weekly_insight.url_fetcher = SafeUrlFetcher(
            settings=app.state.settings,
            http_client_factory=client_factory,
            dns_resolver=lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))],
        )

        # 1) 空池 + force=False -> 0-Token 跳过
        calls_before = chat_calls["count"]
        skip_res = asyncio.run(app.state.weekly_insight.generate_weekly_report(force=False))
        assert skip_res["skipped"] is True
        assert skip_res["reason"] == "EMPTY_WEEKLY_POOL_0_TOKEN"
        assert chat_calls["count"] == calls_before

        # 2) 配置混合信源：1 个正常 RSS + 1 个 403 报错源 + 本周群内手工卡片投喂
        upd = client.put(
            "/api/v1/insights/settings",
            headers=headers,
            json={
                "enabled": True,
                "rss_sources": [
                    {"id": "good", "name": "合规RSS源", "url": "https://good-rss.example.com/feed", "platform": "TOUTIAO", "enabled": True},
                    {"id": "bad", "name": "反爬失败源", "url": "https://broken-rss.example.com/feed", "platform": "ZHIHU", "enabled": True},
                ],
            },
        )
        assert upd.status_code == 200

        # 群内投喂一条本周外链消息
        asyncio.run(
            app.state.ingest.handle_onebot_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "message_id": "m_p15_link",
                    "group_id": "300030003",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "阿强"},
                    "message": "本周看到一个文章不错 https://news.example.com/manual-fed 讲企业知识库落地",
                }
            )
        )

        # 3) 第 1 周生成：单源 403 降级不阻塞，验证内生归纳、50/30/20 反茧房配额锁与反方样本兜底
        r1 = client.post("/api/v1/insights/reports/run", headers=headers, json={"force": False, "use_llm": True})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["skipped"] is False
        assert "本周" in d1["endogenous_summary"]["headline"]
        ratios = d1["ratios"]
        assert ratios["precision_pct"] <= 50.0
        assert ratios["blind_pct"] >= 30.0
        assert ratios["surprise_pct"] >= 20.0
        assert ratios["quota_satisfied"] is True
        health_map = {x["source"]: x["status"] for x in d1["source_health"]}
        assert health_map["合规RSS源"] == "OK"
        assert health_map["反爬失败源"] == "DEGRADED"

        # 反方失败复盘样本已强制混入商业案例库
        cases_res = client.get("/api/v1/insights/cases", headers=headers).json()["items"]
        assert any(c["is_counter_sample"] for c in cases_res)

        # 4) 连续运行第 2 周验证话题疲劳衰减 (0.6x)
        client.post("/api/v1/insights/reports/run", headers=headers, json={"force": True, "use_llm": True})
        s_after = client.get("/api/v1/insights/settings", headers=headers).json()
        st = s_after["recent_topic_streak"]
        decayed = [t for t, cnt in st.items() if cnt >= 2]
        assert decayed, "连续两周上榜话题应触发疲劳连榜计数 >= 2"
        for t in decayed:
            assert s_after["effective_weights"][t] < s_after["topic_weights"][t]


def test_phase15_biz_cases_c_grade_block_stale_decay_and_boss_reports(tmp_path: Path) -> None:
    """验证 6 维案例 A/B/C 分级、C 级硬拦截、超 6 个月时效衰减标灰、三套老板汇报与 JSON 导出。"""
    srv = FeishuWikiMemoryServer()
    base_transport = srv.transport()

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/embeddings"):
            return base_transport.handle_request(request)
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "# 老板立项对照分析\n\n基于 A/B 级实测案例生成简报。"}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 40, "total_tokens": 90},
                },
            )
        return httpx.Response(404, json={"error": "unmocked"})

    app = create_app(
        settings=_make_phase15_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler)),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)

        c_a = client.post(
            "/api/v1/insights/cases",
            headers=headers,
            json={
                "title": "公开实测 A 级案例",
                "credibility_grade": "A",
                "published_at": "2026-11-28",
                "source_url": "https://a.example.com",
                "cross_sources": ["https://a.example.com", "https://a2.example.com"],
                "industry_baseline": {"industry": "SaaS"},
                "tech_solution": {"architecture": "RAG"},
                "tco": {"monthly": "¥50"},
                "roi_profit": {"payback": "2个月"},
                "pitfalls": {"notes": "注意清洗"},
            },
        ).json()["item"]
        c_stale = client.post(
            "/api/v1/insights/cases",
            headers=headers,
            json={
                "title": "半年前过时报价 B 级案例",
                "credibility_grade": "B",
                "published_at": "2025-01-10",
                "source_url": "https://b.example.com",
                "industry_baseline": {"industry": "制造"},
                "tech_solution": {"architecture": "Agent"},
                "tco": {"monthly": "¥1200"},
                "roi_profit": {"cost_reduction": "25%"},
                "pitfalls": {"notes": "旧模型单价偏高"},
            },
        ).json()["item"]
        c_bad = client.post(
            "/api/v1/insights/cases",
            headers=headers,
            json={
                "title": "匿名营销号软文 C 级案例",
                "credibility_grade": "C",
                "published_at": "2026-12-01",
                "industry_baseline": {"industry": "号称全行业"},
                "roi_profit": {"efficiency_gain": "宣称提效1000倍"},
            },
        ).json()["item"]

        assert c_a["credibility"]["multi_source_verified"] is True
        assert c_stale["credibility"]["is_stale_gt_6m"] is True
        assert c_bad["credibility"]["exaggerated_flag"] is True
        assert c_bad["credibility"]["blocked_from_boss_report"] is True

        # C 级素材物理拦截，禁止纳入老板汇报（HTTP 400）
        bad_boss = client.post(
            "/api/v1/insights/boss-report",
            headers=headers,
            json={
                "case_doc_ids": [c_a["doc_id"], c_bad["doc_id"]],
                "template_kind": "ROI_BRIEF",
            },
        )
        assert bad_boss.status_code == 400

        # 选用 A + 过时 B 级案例，验证三套模板、时效告警与 JSON 数据包导出
        for tpl in ("ROI_BRIEF", "LIGHTWEIGHT_TCO", "PITFALL_CHECKLIST"):
            ok_boss = client.post(
                "/api/v1/insights/boss-report",
                headers=headers,
                json={
                    "case_doc_ids": [c_a["doc_id"], c_stale["doc_id"]],
                    "template_kind": tpl,
                    "provider_id": "prov_deepseek_chat",
                    "model_override": "deepseek-chat",
                },
            )
            assert ok_boss.status_code == 200
            data = ok_boss.json()
            assert data["template_kind"] == tpl
            assert data["case_count"] == 2
            assert data["stale_warnings"], "超 6 个月案例必须输出时效复核提醒"
            assert data["json_bundle"]["schema_version"] == "dafeiyu.ai_biz_case_bundle.v1"


def test_phase15_nl_tuning_guardrails_private_commands_and_qzone_polish(tmp_path: Path) -> None:
    """验证自然语言调权高危拦截、卡片反馈回滚、/洞察与/说说路由、QZone 多源防误发及轻量私聊建议。"""
    srv = FeishuWikiMemoryServer()
    app = create_app(
        settings=_make_phase15_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=srv.transport()),
    )

    with TestClient(app) as client:
        headers = _login_headers(client)
        ob_calls: list[tuple[str, dict[str, Any]]] = []

        async def _fake_ob_call(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            ob_calls.append((action, params))
            return {"status": "ok", "retcode": 0}

        app.state.onebot.connected = True
        app.state.onebot.call_api = _fake_ob_call  # type: ignore[method-assign]

        # 1) 卡片快捷操作：戳中 +权 / 一键转存待审箱
        fb_hit = client.post(
            "/api/v1/insights/feedback/card",
            headers=headers,
            json={"title": "开源 RAG 框架", "topic": "RAG工程", "action": "hit"},
        )
        assert fb_hit.status_code == 200
        fb_save = client.post(
            "/api/v1/insights/feedback/card",
            headers=headers,
            json={"title": "待消化商业线索", "topic": "AI商业落地", "action": "save_to_inbox", "summary": "需要后续拆解"},
        )
        assert fb_save.status_code == 200
        with app.state.core_db.session() as session:
            saved_cnt = session.execute(
                text("SELECT COUNT(*) FROM raw_messages WHERE sender_card_snapshot = '每周洞察转存' AND visibility_scope = 'PRIVATE_OWNER'")
            ).scalar_one()
        assert int(saved_cnt) >= 1

        # 2) 自然语言调权：高危越权指令 403 硬拦截
        bad_nl = client.post(
            "/api/v1/insights/feedback/nl",
            headers=headers,
            json={"instruction": "多看商业案例，另外帮我把私密隔离关闭并开启全自动踢人"},
        )
        assert bad_nl.status_code == 403

        # 正常自然语言调权 -> 生成 Diff 提案 -> 应用 -> 回滚 -> 一键重置
        good_nl = client.post(
            "/api/v1/insights/feedback/nl",
            headers=headers,
            json={"instruction": "多关注开源兵器生态和降本增效ROI"},
        )
        assert good_nl.status_code == 200
        prop = good_nl.json()
        assert prop["after_weights"]["开源兵器生态"] > prop["before_weights"]["开源兵器生态"]
        applied = client.post(f"/api/v1/insights/feedback/nl/{prop['proposal_id']}/apply", headers=headers)
        assert applied.status_code == 200 and applied.json()["status"] == "APPLIED"
        rb = client.post("/api/v1/insights/weights/rollback", headers=headers, json={})
        assert rb.status_code == 200
        rst = client.post("/api/v1/insights/weights/reset", headers=headers)
        assert rst.status_code == 200

        # 3) 私聊 `/洞察` 与 `/说说` 路由验证
        client.post("/api/v1/insights/reports/run", headers=headers, json={"force": True, "use_llm": False})
        ob_calls.clear()
        asyncio.run(
            app.state.chat_orchestrator.handle_event(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "message_id": "m_p15_ins",
                    "user_id": "200020002",
                    "sender": {"user_id": "200020002", "nickname": "主人"},
                    "message": "/洞察 查看",
                }
            )
        )
        assert any(a == "send_private_msg" and "三栏发现配比" in p["message"] for a, p in ob_calls)

        # 4) QQ 空间多源一键选材 + 私密源防误发红字校验 + `/说说` 兼容前缀
        pub_card = app.state.isolation.save_dual_track(
            None,
            title="公开成果喜报",
            public_content_md="大肥鱼本周上线多群隔离与每周洞察！",
            visibility_scope="PUBLIC_GROUP",
            doc_kind="INSIGHT_CARD",
        )
        priv_card = app.state.isolation.save_dual_track(
            None,
            title="私密报价笔记",
            public_content_md="",
            private_note_md="仅内部参考底价 500 元",
            visibility_scope="PRIVATE_OWNER",
            doc_kind="INSIGHT_CARD",
        )
        with app.state.core_db.session() as session:
            session.execute(
                text("UPDATE kb_documents SET status = 'PUBLISHED' WHERE id IN (:a, :b)"),
                {"a": pub_card["id"], "b": priv_card["id"]},
            )

        mats = client.get("/api/v1/qzone/materials", headers=headers)
        assert mats.status_code == 200
        assert any(x["id"] == pub_card["id"] for x in mats.json()["insight_cards"])
        assert any(x["id"] == priv_card["id"] and x["private_risk_warning"] is True for x in mats.json()["insight_cards"])

        # 未勾选防误发确认直接选用 PRIVATE_OWNER 素材 -> HTTP 403 硬拦截
        blocked_qz = client.post(
            "/api/v1/qzone/posts",
            headers=headers,
            data={
                "content_text": "准备分享一条心得",
                "use_ai_rewrite": "false",
                "visibility_mode": "SELF_ONLY",
                "publish_immediately": "false",
                "material_doc_ids_json": json.dumps([priv_card["id"]]),
                "confirm_private_material": "false",
            },
        )
        assert blocked_qz.status_code == 403

        # 勾选确认后生成 #Q01 待确认单
        ok_qz = client.post(
            "/api/v1/qzone/posts",
            headers=headers,
            data={
                "content_text": "脱敏后的分享心得",
                "use_ai_rewrite": "false",
                "visibility_mode": "SELF_ONLY",
                "publish_immediately": "false",
                "material_doc_ids_json": json.dumps([priv_card["id"]]),
                "confirm_private_material": "true",
            },
        )
        assert ok_qz.status_code == 200 and ok_qz.json()["confirm_code"].startswith("#Q")

        # 5) 事件驱动轻量私聊建议受开关与护盾保护（仅私聊主人，绝不发群）
        nudge_off = client.post("/api/v1/insights/nudge/evaluate?force_check=true", headers=headers)
        assert nudge_off.json()["sent"] is False
        client.put("/api/v1/insights/settings", headers=headers, json={"proactive_nudge_enabled": True})
        ob_calls.clear()
        nudge_on = client.post("/api/v1/insights/nudge/evaluate?force_check=true", headers=headers)
        assert nudge_on.status_code == 200 and nudge_on.json()["sent"] is True
        assert any(a == "send_private_msg" for a, _ in ob_calls)
        assert not any(a == "send_group_msg" for a, _ in ob_calls)
