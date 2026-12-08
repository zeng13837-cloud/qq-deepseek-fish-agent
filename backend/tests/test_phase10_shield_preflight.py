"""Phase 10 自动化验收测试：工作区控制面板逻辑、VPN 强拦截、账号安全护盾、5.0s 并发探针与全局中文转译。"""

from __future__ import annotations

import ast
import asyncio
import json
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.main import create_app
from app.services.account_shield import GLOBAL_OWNER_PROFILE_ID, read_global_pref

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_LAUNCHER_DIR = _PROJECT_ROOT / "launcher"
if str(_LAUNCHER_DIR) not in sys.path:
    sys.path.insert(0, str(_LAUNCHER_DIR))

import console_app
import vpn_guard


def _make_p10_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = _PROJECT_ROOT / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "admin",
        "web_admin_password": "StrongPhase10Password!2026",
        "jwt_secret_key": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "phase10-ws-token",
        "siliconflow_api_key": "sk-sf-p10-secret-1122",
        "deepseek_api_key": "sk-ds-p10-secret-3344",
        "feishu_enabled": False,
        "enable_scheduler": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _login_headers(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "StrongPhase10Password!2026"},
    )
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_phase10_ast_zero_httpx_and_zero_llm_gate() -> None:
    """严守 ADR-013 与铁律 #2：preflight 禁导 httpx/LLM，护盾/转译/VPN门禁禁导 LLM。"""
    app_dir = _PROJECT_ROOT / "backend" / "app"
    preflight_tree = ast.parse((app_dir / "services" / "preflight.py").read_text(encoding="utf-8"))
    for node in ast.walk(preflight_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in {"httpx", "requests", "aiohttp", "openai", "anthropic"}
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in {"httpx", "requests", "aiohttp", "openai", "anthropic"}

    for target in (
        app_dir / "services" / "account_shield.py",
        app_dir / "gateway" / "error_translator.py",
        _LAUNCHER_DIR / "vpn_guard.py",
        _LAUNCHER_DIR / "console_app.py",
    ):
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"openai", "anthropic", "google"}
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in {"openai", "anthropic", "google"}


def test_phase10_vpn_guard_blocking_and_preflight_5s_budget(tmp_path: Path) -> None:
    """验证 VPN/TUN 境外跳变强拦截与 Preflight 5.0s 并发预算及 7+2 探针输出。"""
    blocked = vpn_guard.evaluate_vpn_risk(
        vpn_guard_enabled=True,
        probe_fn=lambda: {
            "direct_exit_ip": "198.51.100.1",
            "direct_exit_country": "US",
            "direct_exit_region": "California",
            "domestic_probe_ok": False,
            "overseas_reachable": True,
        },
        wininet_reader=lambda: {"enabled": True, "server": "127.0.0.1:7890"},
        env_reader=dict,
    )
    assert blocked.allowed is False
    assert blocked.risk_level == "BLOCK"
    assert "TUN" in blocked.summary_zh or "境外" in blocked.summary_zh

    safe = vpn_guard.evaluate_vpn_risk(
        vpn_guard_enabled=True,
        probe_fn=lambda: {
            "direct_exit_ip": "114.114.114.114",
            "direct_exit_country": "CN",
            "direct_exit_region": "Shanghai",
            "domestic_probe_ok": True,
            "overseas_reachable": False,
        },
        wininet_reader=lambda: {"enabled": False, "server": ""},
        env_reader=dict,
    )
    assert safe.allowed is True
    assert safe.risk_level == "SAFE"

    # Preflight 并发预算（模拟慢外部 QZone 探针 2.0s 超时保护 + VPN 回调注入）
    app = create_app(settings=_make_p10_settings(tmp_path))
    with TestClient(app) as client:
        headers = _login_headers(client)

        async def _slow_qzone_probe() -> dict[str, Any]:
            await asyncio.sleep(2.2)
            return {"status": "pass", "summary": "should timeout inside 1.5s"}

        app.state.preflight.vpn_probe = lambda: blocked.to_dict()
        app.state.preflight.qzone_probe = _slow_qzone_probe

        t0 = time.perf_counter()
        pf_resp = client.post("/api/v1/system/preflight-check", headers=headers)
        elapsed = time.perf_counter() - t0
        assert pf_resp.status_code == 200
        assert elapsed < 4.5
        pdata = pf_resp.json()
        assert [c["key"] for c in pdata["checks"]] == [
            "napcat_ws",
            "group_admin_role",
            "backfill_readiness",
            "model_providers",
            "backup_and_alerts",
            "databases_and_vectors",
            "feishu_wiki",
        ]
        v2_map = {p["key"]: p for p in pdata["v2_probes"]}
        assert v2_map["account_shield_and_vpn"]["status"] == "warn"
        assert v2_map["qzone_cookie_health"]["status"] == "warn"


def test_phase10_account_shield_nursing_rate_limit_and_global_owner_compat(tmp_path: Path) -> None:
    """验证静默养号观察模式（0-Token录制正常/对外零发送）、全账号级总阀、掉线锁、QZone降档与V1兼容。"""
    now_mono = [1000.0]

    def _mock_chat_transport() -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(200, json={"data": [{"embedding": [0.1] * 8}], "usage": {"total_tokens": 5}})
            if "qzone.qq.com" in str(request.url):
                return httpx.Response(200, json={"code": -3000, "message": "verify required"})
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "模拟正常回复"}}], "usage": {"total_tokens": 12}},
            )

        return httpx.MockTransport(handler)

    app = create_app(
        settings=_make_p10_settings(tmp_path),
        http_client_factory=lambda: httpx.AsyncClient(transport=_mock_chat_transport()),
    )
    with TestClient(app) as client:
        headers = _login_headers(client)

        # 1) 验证 V1 旧主群行 _feishu_prefs 写入后，GLOBAL_OWNER 平滑回退并同步，且不混入 /system/info 主群展示
        with app.state.core_db.session() as session:
            session.execute(
                text(
                    "UPDATE group_profiles SET dynamic_schema_json = :dyn WHERE id = 'prof_incubation_main'"
                ),
                {"dyn": json.dumps({"_feishu_prefs": {"enabled": True}}, ensure_ascii=False)},
            )
        migrated = read_global_pref(
            app.state.core_db, "_feishu_prefs", lambda: {"enabled": False}
        )
        assert migrated["enabled"] is True

        # 2) 开启静默养号观察模式 -> 0-Token 采集与 Web 后台正常，但对外群/私聊/QZone 零发送
        sh_res = client.put(
            "/api/v1/system/shield",
            headers=headers,
            json={"quiet_nursing_mode": True, "global_send_per_min_limit": 2},
        )
        assert sh_res.status_code == 200
        assert sh_res.json()["quiet_nursing_mode"] is True

        info_res = client.get("/api/v1/system/info", headers=headers)
        assert info_res.status_code == 200
        assert info_res.json()["runtime_context"]["id"] == "prof_incubation_main"
        assert info_res.json()["runtime_context"]["id"] != GLOBAL_OWNER_PROFILE_ID

        app.state.onebot.connected = True
        ob_sent: list[tuple[str, dict[str, Any]]] = []

        async def _fake_call(action: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
            del timeout
            if action == "get_cookies":
                return {"cookies": "uin=o100010001; p_skey=fake_p_skey_123"}
            ob_sent.append((action, params))
            return {"status": "ok", "retcode": 0}

        app.state.onebot.call_api = _fake_call  # type: ignore[method-assign]

        asyncio.run(
            app.state.onebot.on_event(
                {
                    "post_type": "message",
                    "message_type": "group",
                    "group_id": "300030003",
                    "message_id": "m_nurse_1",
                    "user_id": "55555",
                    "sender": {"user_id": "55555", "nickname": "群友A"},
                    "message": "@大肥鱼 帮我查下方案",
                }
            )
        )
        # 0-Token 录制照常入库，但绝不调用 send_group_msg
        assert len(ob_sent) == 0
        with app.state.core_db.session() as session:
            cnt = session.execute(
                text("SELECT COUNT(*) FROM raw_messages WHERE onebot_message_id = 'm_nurse_1'")
            ).scalar_one()
            assert int(cnt) == 1

        # 3) 关闭静默养号，测试全账号级分钟发送总阀（限额 2，第 3 条截断）
        app.state.account_shield._clock = lambda: now_mono[0]
        client.put("/api/v1/system/shield", headers=headers, json={"quiet_nursing_mode": False})
        assert app.state.account_shield.check_outbound_allowed("group_reply", consume=True)[0] is True
        assert app.state.account_shield.check_outbound_allowed("private_reply", consume=True)[0] is True
        ok_3, reason_3 = app.state.account_shield.check_outbound_allowed("qzone", consume=True)
        assert ok_3 is False
        assert "总阀" in reason_3

        # 推进 61 秒后总阀恢复
        now_mono[0] += 61.0
        assert app.state.account_shield.check_outbound_allowed("qzone", consume=False)[0] is True

        # 4) 模拟 QZone -3000 风控码自动将自由度降档为 CONFIRM_REQUIRED
        client.put(
            "/api/v1/qzone/settings",
            headers=headers,
            json={"freedom_mode": "OWNER_DIRECT_ALLOWED"},
        )
        q_res = client.post(
            "/api/v1/qzone/posts",
            headers=headers,
            data={
                "content_text": "今天完成了一个很棒的增量版本。",
                "publish_immediately": "true",
            },
        )
        assert q_res.status_code == 200
        assert q_res.json()["status"] == "FALLBACK_MANUAL"
        assert "CONFIRM_REQUIRED" in (q_res.json()["error_message"] or "")
        q_cfg = client.get("/api/v1/qzone/settings", headers=headers).json()
        assert q_cfg["freedom_mode"] == "CONFIRM_REQUIRED"

        # 5) 模拟风控掉线触发停机锁 -> 人工清除恢复
        asyncio.run(app.state.onebot.on_disconnected("异地登录风控强退 code=1006"))
        assert app.state.account_shield.get_status()["disconnect_protection_locked"] is True
        client.put("/api/v1/system/shield", headers=headers, json={"clear_disconnect_lock": True})
        assert app.state.account_shield.get_status()["disconnect_protection_locked"] is False


def test_phase10_console_env_bak_restore_protocol_and_no_raw_traceback(tmp_path: Path) -> None:
    """验证控制面板 .env.bak 本地读写脱敏、四步原子还原与回滚、排障包零泄密及全局中文异常拦截。"""
    # 1) 本地 .env 写入前必生成 .env.bak 且掩码不泄露明文
    env_file = tmp_path / ".env"
    env_file.write_text("# 注释保留\nBOT_QQ_ACCOUNT=10001\nSILICONFLOW_API_KEY=sk-old-secret-9999\n", encoding="utf-8")
    bak = console_app.write_env_file_safe(env_file, {"SILICONFLOW_API_KEY": "sk-new-secret-8888", "VPN_GUARD_ENABLED": "true"})
    assert bak is not None and bak.is_file()
    assert "sk-old-secret-9999" in bak.read_text(encoding="utf-8")
    new_txt = env_file.read_text(encoding="utf-8")
    assert "# 注释保留" in new_txt
    assert "sk-new-secret-8888" in new_txt
    assert console_app.mask_env_value("SILICONFLOW_API_KEY", "sk-new-secret-8888").startswith("sk-")
    assert "8888" in console_app.mask_env_value("SILICONFLOW_API_KEY", "sk-new-secret-8888")
    assert "sk-new-secret" not in console_app.mask_env_value("SILICONFLOW_API_KEY", "sk-new-secret-8888")

    # 2) 四步命名卷原子还原协议与 integrity_check 失败自动回滚
    proj = tmp_path / "proj"
    (proj / "deploy").mkdir(parents=True)
    (proj / "data" / "backups").mkdir(parents=True)
    good_zip = proj / "data" / "backups" / "dafeiyu_backup_20261205_090000.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        for dbn in ("core.db", "kb_public_vec.db", "kb_private_vec.db"):
            zf.writestr(f"db/{dbn}", b"SQLite format 3\x00dummy")

    recorded_cmds: list[list[str]] = []

    def _ok_runner(cmd: list[str]) -> Any:
        recorded_cmds.append(cmd)
        return type("CP", (), {"returncode": 0, "stdout": "OK", "stderr": ""})()

    restore_ok = console_app.restore_db_volume_atomic(
        zip_path=good_zip,
        project_root=proj,
        docker_bin="docker.exe",
        runner=_ok_runner,
        health_checker=lambda: True,
    )
    assert restore_ok["healthy"] is True
    assert Path(restore_ok["guard_snapshot"]).is_file()
    assert any("stop" in c and "dafeiyu-app" in c for c in recorded_cmds)
    assert any("integrity_check" in " ".join(c) for c in recorded_cmds)
    assert any("up" in c and "dafeiyu-app" in c for c in recorded_cmds)

    # 模拟第 3 步 integrity_check 失败 -> 自动触发回滚与拉起
    rb_cmds: list[list[str]] = []

    def _fail_integrity_runner(cmd: list[str]) -> Any:
        rb_cmds.append(cmd)
        if any("integrity_check" in part for part in cmd):
            return type("CP", (), {"returncode": 1, "stdout": "", "stderr": "integrity_check failed"})()
        return type("CP", (), {"returncode": 0, "stdout": "OK", "stderr": ""})()

    try:
        console_app.restore_db_volume_atomic(
            zip_path=good_zip,
            project_root=proj,
            docker_bin="docker.exe",
            runner=_fail_integrity_runner,
            health_checker=lambda: True,
        )
        raise AssertionError("应该抛出 integrity_check 失败异常")
    except RuntimeError as exc:
        assert "回滚" in str(exc)
        assert "integrity_check" in console_app.translate_error_zh(exc) or "回滚" in console_app.translate_error_zh(exc)
    assert any("up" in c and "dafeiyu-app" in c for c in rb_cmds)

    # 3) 脱敏排障包零明文密钥 + 全局中文异常拦截器零裸英文 Traceback
    (proj / "deploy" / ".env").write_text(
        "SILICONFLOW_API_KEY=sk-very-secret-token-7777\nTARGET_GROUP_ID=300030003\n",
        encoding="utf-8",
    )
    diag_zip = console_app.export_sanitized_diagnostics_zip(project_root=proj, docker_bin="missing_docker_test")
    with zipfile.ZipFile(diag_zip, "r") as zf:
        summary_txt = zf.read("diagnostics_summary.json").decode("utf-8")
        assert "sk-very-secret-token-7777" not in summary_txt
        assert "300030003" in summary_txt

    app = create_app(settings=_make_p10_settings(tmp_path / "exc_app"))
    boom_router = APIRouter()

    @boom_router.get("/api/v1/_test_boom")
    def _boom() -> dict[str, str]:
        raise RuntimeError("Traceback (most recent call last): secret sk-leak-999999")

    assert isinstance(boom_router.routes[0], APIRoute)
    app.router.routes.insert(0, boom_router.routes[0])
    with TestClient(app, raise_server_exceptions=False) as client:
        r_err = client.get("/api/v1/_test_boom")
        assert r_err.status_code == 500
        body = r_err.json()
        assert "Traceback" not in json.dumps(body, ensure_ascii=False)
        assert "sk-leak-999999" not in json.dumps(body, ensure_ascii=False)
        assert "error_code" in body and "remediation" in body

    # 4) 验证控制面板读取 NapCat 密钥与立即热备命令封装
    tok = console_app.read_napcat_webui_token(
        project_root=proj,
        docker_bin="docker.exe",
        runner=lambda _cmd: type("CP", (), {"returncode": 0, "stdout": "abc123token\n", "stderr": ""})(),
    )
    assert tok == "abc123token"

    bak_info = console_app.trigger_online_backup_now(
        project_root=proj,
        docker_bin="docker.exe",
        runner=lambda _cmd: type(
            "CP",
            (),
            {
                "returncode": 0,
                "stdout": '{"filename":"dafeiyu_backup_20261205_120000.zip","size_bytes":2048}\n',
                "stderr": "",
            },
        )(),
    )
    assert bak_info["filename"] == "dafeiyu_backup_20261205_120000.zip"
    assert bak_info["size_bytes"] == 2048
