"""Phase 0 自动化验收测试：三物理库隔离、WAL/FULL 事务保护、Alembic 基线与 JWT 鉴权。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.db.init_db import DEFAULT_AGENT_ID, DEFAULT_PROFILE_ID, bootstrap_databases
from app.db.vectors import PrivateVectorStore, PublicVectorStore
from app.main import create_app


def _make_test_settings(tmp_path: Path, **overrides: object) -> Settings:
    docs_dir = Path(__file__).resolve().parents[2] / "docs"
    defaults: dict[str, object] = {
        "dafeiyu_data_dir": tmp_path / "data",
        "dafeiyu_docs_dir": docs_dir,
        "web_admin_username": "master_admin",
        "web_admin_password": "StrongTestPassword!2026",
        "jwt_secret_key": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        "bot_qq_account": "100010001",
        "master_qq_id": "200020002",
        "target_group_id": "300030003",
        "onebot_ws_token": "ws-secret-token-xyz987",
        "siliconflow_api_key": "sk-siliconflow-super-secret-123456",
        "deepseek_api_key": "sk-deepseek-super-secret-abcdef",
        "feishu_app_secret": "fs-app-secret-top-confidential",
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def test_three_physical_dbs_and_alembic_schema(tmp_path: Path) -> None:
    """验证三物理库初始化成功、25 张核心表/虚表完整、PRAGMA 与外键生效、种子幂等。"""
    settings = _make_test_settings(tmp_path)
    core_db, public_vec, private_vec, summary = bootstrap_databases(settings)

    try:
        # 1. 验证三物理库独立落盘
        assert settings.core_db_path.exists()
        assert settings.public_vec_db_path.exists()
        assert settings.private_vec_db_path.exists()
        assert len({settings.core_db_path, settings.public_vec_db_path, settings.private_vec_db_path}) == 3

        # 2. 验证 WAL + FULL + FK + busy_timeout
        pragmas = summary["core"]
        assert pragmas["journal_mode"] == "wal"
        assert pragmas["synchronous"] == 2
        assert pragmas["foreign_keys"] == 1
        assert pragmas["busy_timeout_ms"] >= 5000

        # 3. 验证 26 张业务表/虚表 + alembic_version + 门禁视图 + 删除触发器
        tables = set(pragmas["tables"])
        assert "alembic_version" in tables
        business_tables = tables - {"alembic_version"}
        assert len(business_tables) == 26, f"期望 26 张表与虚表，实际 {len(business_tables)}: {sorted(business_tables)}"
        assert "v_public_published_docs" in pragmas["views"]
        assert "trg_kb_chunks_after_delete" in pragmas["triggers"]

        # 4. 验证外键约束与幂等默认种子
        with core_db.session() as session:
            agent_count = session.execute(
                text("SELECT COUNT(*) FROM agents WHERE id = :id"),
                {"id": DEFAULT_AGENT_ID},
            ).scalar_one()
            profile_count = session.execute(
                text("SELECT COUNT(*) FROM group_profiles WHERE id = :id"),
                {"id": DEFAULT_PROFILE_ID},
            ).scalar_one()
            assert agent_count == 1
            assert profile_count == 1

            with pytest.raises(IntegrityError):
                session.execute(
                    text(
                        "INSERT INTO group_profiles(id, agent_id, group_name) "
                        "VALUES ('bad_prof', 'non_existent_agent', '非法群')"
                    )
                )
                session.flush()
    finally:
        core_db.dispose()

    # 5. 二次启动幂等性检查
    core_db_2, _, _, _ = bootstrap_databases(settings)
    core_db_2.dispose()
    assert isinstance(public_vec, PublicVectorStore)
    assert isinstance(private_vec, PrivateVectorStore)


def test_vector_store_physical_isolation_and_knn(tmp_path: Path) -> None:
    """验证公开库与私密库独立加载 sqlite-vec，禁止交叉建表且检索完全隔离。"""
    db_dir = tmp_path / "db"
    public_store = PublicVectorStore(db_dir)
    private_store = PrivateVectorStore(db_dir)

    # 代码铁律 #1：禁止公开库连接操作私密表，禁止私密库连接操作公开表，禁止跨文件构造
    with pytest.raises(ValueError, match="作用域表前缀隔离失败"):
        public_store.ensure_table("vec_private_bge_m3_4_g1", 4)
    with pytest.raises(ValueError, match="作用域表前缀隔离失败"):
        private_store.ensure_table("vec_public_bge_m3_4_g1", 4)

    pub_table = "vec_public_bge_m3_4_g1"
    priv_table = "vec_private_bge_m3_4_g1"
    public_store.ensure_table(pub_table, 4)
    private_store.ensure_table(priv_table, 4)

    public_store.upsert_vector(pub_table, 101, [1.0, 0.0, 0.0, 0.0])
    private_store.upsert_vector(priv_table, 999, [1.0, 0.0, 0.0, 0.0])

    pub_hits = public_store.search_knn(pub_table, [1.0, 0.0, 0.0, 0.0], top_k=5)
    priv_hits = private_store.search_knn(priv_table, [1.0, 0.0, 0.0, 0.0], top_k=5)

    assert [cid for cid, _ in pub_hits] == [101]
    assert [cid for cid, _ in priv_hits] == [999]


def test_jwt_auth_and_secret_masking(tmp_path: Path) -> None:
    """验证单管理员 JWT 登录鉴权、占位密码拦截与响应密钥零明文泄漏。"""
    settings = _make_test_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        # 1. 公开健康接口无需 Token
        health = client.get("/api/v1/system/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        # 2. 受保护接口无 Token 必须 401
        unauth = client.get("/api/v1/system/info")
        assert unauth.status_code == 401

        # 3. 错误密码拒绝登录
        bad_login = client.post(
            "/api/v1/auth/login",
            json={"username": "master_admin", "password": "wrong-password"},
        )
        assert bad_login.status_code == 401

        # 4. 正确登录并换取 Token 访问受保护系统信息
        good_login = client.post(
            "/api/v1/auth/login",
            json={"username": "master_admin", "password": "StrongTestPassword!2026"},
        )
        assert good_login.status_code == 200
        token = good_login.json()["access_token"]

        info_resp = client.get(
            "/api/v1/system/info",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert info_resp.status_code == 200
        raw_body = info_resp.text

        # 5. 代码铁律 #6：严禁在返回结果中出现任何原始敏感凭据
        for secret in (
            "StrongTestPassword!2026",
            "0123456789abcdef",
            "sk-siliconflow-super-secret-123456",
            "sk-deepseek-super-secret-abcdef",
            "fs-app-secret-top-confidential",
            "ws-secret-token-xyz987",
        ):
            assert secret not in raw_body

        data = info_resp.json()
        assert data["settings_masked"]["providers"]["siliconflow"].startswith("sk-")
        assert "****" in data["settings_masked"]["providers"]["siliconflow"]
        assert data["databases"]["core"]["journal_mode"] == "wal"
        assert data["databases"]["public_vec"]["scope"] == "PUBLIC_GROUP"
        assert data["databases"]["private_vec"]["scope"] == "PRIVATE_OWNER"

    # 6. 拒绝仍为模板占位符的管理员密码登录
    placeholder_settings = _make_test_settings(
        tmp_path / "placeholder",
        web_admin_password="CHANGE_ME_STRONG_PASSWORD",
    )
    with TestClient(create_app(placeholder_settings)) as p_client:
        resp = p_client.post(
            "/api/v1/auth/login",
            json={"username": "master_admin", "password": "CHANGE_ME_STRONG_PASSWORD"},
        )
        assert resp.status_code == 401


def test_phase0_no_llm_sdk_imported() -> None:
    """确认 Phase 0 基础层未混入任何 LLM SDK 依赖。"""
    import sys

    for forbidden in ("openai", "anthropic", "google.generativeai"):
        assert forbidden not in sys.modules
