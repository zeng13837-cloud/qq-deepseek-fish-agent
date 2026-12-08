"""Phase 13 前后端契约、双主题规范、SPA 静态托管与组件退场验收测试。"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_phase13_settings(tmp_path: Path) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    return Settings(
        dafeiyu_data_dir=tmp_path / "data",
        dafeiyu_docs_dir=docs_dir,
        web_admin_username="admin",
        web_admin_password="StrongPhase13Password!2026",
        jwt_secret_key="0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        bot_qq_account="100010001",
        master_qq_id="200020002",
        target_group_id="300030003",
        onebot_ws_token="phase13-ws-token",
        enable_scheduler=False,
        feishu_enabled=False,
    )


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase13Password!2026"},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_phase13_frontend_artifacts_theme_and_copilot_retirement() -> None:
    """验证双主题 CSS、SVG 组件、Arsenal 页、静态构建产物及旧 CopilotDrawer 退场。"""
    repo_root = Path(__file__).resolve().parents[2]

    # 1) 无论在宿主机还是多阶段精简 Linux 容器，都必须存在编译后的静态前端产物且不含 CopilotDrawer
    static_dir = repo_root / "backend" / "static"
    static_index = static_dir / "index.html"
    assert static_index.is_file(), "frontend npm run build 产物未输出至 backend/static/index.html"

    css_files = list((static_dir / "assets").glob("*.css"))
    js_files = list((static_dir / "assets").glob("*.js"))
    assert css_files and js_files, "backend/static/assets 缺少构建后的 JS/CSS 文件"
    css_bundle = "\n".join(f.read_text(encoding="utf-8") for f in css_files)
    js_bundle = "\n".join(f.read_text(encoding="utf-8") for f in js_files)
    assert "cockpit" in css_bundle and "dfy-flow-edge" in css_bundle
    assert "CopilotDrawer" not in js_bundle
    assert "/api/v1/lab/curriculum" in js_bundle
    assert "/api/v1/agent/floating/chat" in js_bundle
    assert "/api/v1/arsenal/repos" in js_bundle

    # 2) 若处于含 frontend/ 源码的开发环境，逐文件校验源码与组件交付物
    fe_src = repo_root / "frontend" / "src"
    if fe_src.is_dir():
        expected_files = [
            fe_src / "styles" / "themes.css",
            fe_src / "hooks" / "useThemeMode.tsx",
            fe_src / "components" / "ScopeBadge.tsx",
            fe_src / "components" / "QuickGuideModal.tsx",
            fe_src / "components" / "FloatingAgentWidget.tsx",
            fe_src / "components" / "RelatedKnowledgePanel.tsx",
            fe_src / "components" / "lab" / "LabSvgVisuals.tsx",
            fe_src / "pages" / "ArsenalPage.tsx",
            fe_src / "api" / "labV2.ts",
            fe_src / "api" / "floatingAgent.ts",
            fe_src / "api" / "arsenal.ts",
        ]
        for path in expected_files:
            assert path.is_file(), f"缺少 Phase 13 交付文件: {path}"

        retired = fe_src / "components" / "CopilotDrawer.tsx"
        assert not retired.exists(), "旧局部 CopilotDrawer.tsx 必须正式移除"

        for tsx in fe_src.rglob("*.ts*"):
            text = tsx.read_text(encoding="utf-8")
            assert "<CopilotDrawer" not in text and "components/CopilotDrawer" not in text, (
                f"{tsx.name} 中残留 CopilotDrawer 代码引用"
            )

        themes_css = (fe_src / "styles" / "themes.css").read_text(encoding="utf-8")
        assert '[data-ui-mode="cockpit"]' in themes_css
        assert '[data-ui-mode="lab"]' in themes_css
        assert '[data-eye-care="soft"]' in themes_css


def test_phase13_api_contracts_spa_and_chinese_errors(tmp_path: Path) -> None:
    """验证前端 api/*.ts 调用的全部 /api/v1/* 契约、SPA 回退及异常中文拦截。"""
    repo_root = Path(__file__).resolve().parents[2]
    fe_api_dir = repo_root / "frontend" / "src" / "api"
    app = create_app(settings=_make_phase13_settings(tmp_path))

    # 1) 从 OpenAPI Schema 提取全部 FastAPI 真实注册路由正则
    openapi_paths = list(app.openapi().get("paths", {}).keys())
    param_pat = re.compile(r"\{[^}]+\}")
    route_regexes: list[re.Pattern[str]] = [
        re.compile("^" + param_pat.sub(r"[^/]+", p) + "$") for p in openapi_paths
    ]

    if fe_api_dir.is_dir():
        for api_file in ("labV2.ts", "floatingAgent.ts", "arsenal.ts", "system.ts"):
            src = (fe_api_dir / api_file).read_text(encoding="utf-8")
            for match in re.findall(r'["`](/api/v1/[^"`?]+)', src):
                normalized = re.sub(r"\$\{[^}]+\}", "placeholder", match)
                assert any(rx.match(normalized) for rx in route_regexes), (
                    f"{api_file} 引用的接口路径 {match} 未在 FastAPI 注册"
                )

    with TestClient(app) as client:
        headers = _login_headers(client)

        # 2) SPA 前端路由与未知 API JSON 404 隔离（无裸英文 Traceback）
        for spa_path in ("/", "/overview", "/lab", "/arsenal"):
            r = client.get(spa_path)
            assert r.status_code == 200
            assert "text/html" in r.headers.get("content-type", "")

        bad_api = client.get("/api/v1/nonexistent_phase13_check", headers=headers)
        assert bad_api.status_code == 404
        assert "Traceback" not in bad_api.text

        # 3) Phase 10~12 V2 核心交互契约逐项连通校验
        shield_get = client.get("/api/v1/system/shield", headers=headers)
        assert shield_get.status_code == 200
        assert "quiet_nursing_mode" in shield_get.json()

        shield_put = client.put(
            "/api/v1/system/shield",
            headers=headers,
            json={"quiet_nursing_mode": True},
        )
        assert shield_put.status_code == 200
        assert shield_put.json()["quiet_nursing_mode"] is True

        cur = client.get("/api/v1/lab/curriculum", headers=headers)
        assert cur.status_code == 200
        assert cur.json()["weights"]["rag_and_db_pct"] == 70

        cands = client.get("/api/v1/lab/xray/candidates", headers=headers)
        assert cands.status_code == 200
        assert "kb_docs" in cands.json()

        fl_st = client.get("/api/v1/agent/floating/status", headers=headers)
        assert fl_st.status_code == 200
        assert fl_st.json()["session_type"] == "WEB_COPILOT"

        fl_diag = client.get("/api/v1/agent/floating/diagnose", headers=headers)
        assert fl_diag.status_code == 200
        assert fl_diag.json()["read_only"] is True

        fl_gov = client.get("/api/v1/agent/floating/governance", headers=headers)
        assert fl_gov.status_code == 200
        assert "items" in fl_gov.json()

        ars_prev = client.post(
            "/api/v1/arsenal/import/preview",
            headers=headers,
            json={"md_text": "1. [fastapi](https://github.com/fastapi/fastapi)"},
        )
        assert ars_prev.status_code == 200
        assert ars_prev.json()["expected_count"] == 1
        assert ars_prev.json()["structural_count"] >= 1

        rules = client.get("/api/v1/pipeline/ingest-rules", headers=headers)
        assert rules.status_code == 200
        assert "default_channel" in rules.json()
