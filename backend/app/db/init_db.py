"""三物理库初始化、Alembic 迁移驱动与 V1 默认上下文种子写入。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.config import Settings
from app.db.core import CoreDatabaseManager
from app.db.vectors import PrivateVectorStore, PublicVectorStore

DEFAULT_AGENT_ID = "agent_dafeiyu"
DEFAULT_PROFILE_ID = "prof_incubation_main"


def _backend_root() -> Path:
    return Path(__file__).resolve().parents[2]


def resolve_schema_sql_path(schema_path: Path | None = None) -> Path:
    """定位 docs/schema.sql，确保 Alembic 与代码共享唯一表结构真相源。"""
    if schema_path and schema_path.exists():
        return schema_path
    fallback = _backend_root().parent / "docs" / "schema.sql"
    if fallback.exists():
        return fallback
    raise FileNotFoundError(f"找不到基线数据库定义文件 schema.sql: {schema_path or fallback}")


def apply_schema_sql(raw_conn: sqlite3.Connection, schema_path: Path) -> None:
    """执行 schema.sql（剥离连接级 PRAGMA 语句，由连接钩子统一接管）。"""
    sql_text = schema_path.read_text(encoding="utf-8")
    filtered_lines = [
        line
        for line in sql_text.splitlines()
        if not line.strip().upper().startswith("PRAGMA ")
    ]
    raw_conn.executescript("\n".join(filtered_lines))


def run_alembic_upgrade(core_db_path: Path, schema_sql_path: Path) -> None:
    """以编程方式执行 Alembic upgrade head，确保建表与迁移版本号同步。"""
    alembic_cfg = Config(str(_backend_root() / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_backend_root() / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite+pysqlite:///{core_db_path.as_posix()}")
    alembic_cfg.attributes["schema_sql_path"] = str(schema_sql_path)
    command.upgrade(alembic_cfg, "head")


def ensure_data_directories(settings: Settings) -> None:
    """确保运行所需的持久化目录存在。"""
    for directory in (
        settings.db_dir,
        settings.data_dir / "raw_attachments",
        settings.data_dir / "markdown_vault" / "public",
        settings.data_dir / "markdown_vault" / "private",
        settings.data_dir / "backups",
    ):
        directory.mkdir(parents=True, exist_ok=True)


def seed_default_v1_context(core_db: CoreDatabaseManager, settings: Settings) -> None:
    """幂等初始化 V1 默认大肥鱼 Agent 与主孵化群配置记录。"""
    qq_group_id = settings.target_group_id.strip() or None
    with core_db.session() as session:
        session.execute(
            text(
                """
                INSERT OR IGNORE INTO agents (id, code, name, role_desc, persona_prompt, status)
                VALUES (:id, :code, :name, :role_desc, :persona_prompt, 'ACTIVE')
                """
            ),
            {
                "id": DEFAULT_AGENT_ID,
                "code": "dafeiyu",
                "name": "大肥鱼",
                "role_desc": "项目孵化群高纯度创意资产官与严守边界的群务分身",
                "persona_prompt": "严谨认真、强制溯源、绝不编造；群内克制简练，私聊与后台深入透彻。",
            },
        )
        session.execute(
            text(
                """
                INSERT OR IGNORE INTO group_profiles (
                    id, agent_id, qq_group_id, group_name, project_id, active_phase, scene_template
                )
                VALUES (
                    :id, :agent_id, :qq_group_id, :group_name, 'proj_default', 'INCUBATION', 'PROJECT_INCUBATION'
                )
                """
            ),
            {
                "id": DEFAULT_PROFILE_ID,
                "agent_id": DEFAULT_AGENT_ID,
                "qq_group_id": qq_group_id,
                "group_name": "默认项目孵化群",
            },
        )
        _seed_default_model_providers(session)
        _seed_default_vector_registries(session)
        _seed_default_core_memories(session)


def _seed_default_core_memories(session: Any) -> None:
    """幂等写入 V1 默认 L0 底线规则与 L1 SOP 模板（仅在 core_memories 为空时触发）。"""
    existing_count = int(
        session.execute(text("SELECT COUNT(*) FROM core_memories")).scalar_one() or 0
    )
    if existing_count > 0:
        return

    defaults = [
        {
            "id": "mem_l0_persona_core",
            "layer": "L0_CORE",
            "category": "PERSONA",
            "scope": "PUBLIC_GROUP",
            "title": "大肥鱼严谨人设基线",
            "content": "群内表达简练克制、结构化、不水群；私聊与后台分析深入透彻、直击本质。",
            "tokens": 42,
            "priority": 10,
        },
        {
            "id": "mem_l0_anti_hallucination",
            "layer": "L0_CORE",
            "category": "OWNER_PREF",
            "scope": "PUBLIC_GROUP",
            "title": "反幻觉与强制溯源铁律",
            "content": "引用知识库回答必须附带真实出处或日期；未检索到明确依据时诚实告知未收录，严禁编造。",
            "tokens": 48,
            "priority": 20,
        },
        {
            "id": "mem_l0_privacy_fence",
            "layer": "L0_CORE",
            "category": "PRIVACY_RULE",
            "scope": "PRIVATE_OWNER",
            "title": "双轨隐私与预算脱敏红线",
            "content": "群聊绝对禁止泄露主人私密批注、真实QQ号、已撤回内容或系统预算余额细节。",
            "tokens": 45,
            "priority": 30,
        },
        {
            "id": "mem_l1_sop_group_quiet",
            "layer": "L1_SOP",
            "category": "SOP_RULE",
            "scope": "PUBLIC_GROUP",
            "title": "群聊零打扰双触发 SOP",
            "content": "仅在收到明确 @大肥鱼 或主人显式指令前缀时回应，日常闲聊保持静默录制。",
            "tokens": 42,
            "priority": 100,
        },
        {
            "id": "mem_l1_sop_private_tags",
            "layer": "L1_SOP",
            "category": "SOP_RULE",
            "scope": "PRIVATE_OWNER",
            "title": "私聊双库回答显式角标 SOP",
            "content": "私聊综合公开库与私密库作答时，必须在对应条目明确标注 [公开] 或 [私密]。",
            "tokens": 44,
            "priority": 110,
        },
    ]
    for idx, item in enumerate(defaults):
        session.execute(
            text(
                """
                INSERT INTO core_memories (
                    id, agent_id, profile_id, group_id, project_id, phase,
                    visibility_scope, memory_layer, category, title, content,
                    token_count, priority, is_enabled, source_ref, current_version
                ) VALUES (
                    :id, :aid, :pid, '', 'proj_default', 'INCUBATION',
                    :scope, :layer, :cat, :title, :content,
                    :tokens, :prio, 1, 'system_seed', 1
                )
                """
            ),
            {
                "id": item["id"],
                "aid": DEFAULT_AGENT_ID,
                "pid": DEFAULT_PROFILE_ID,
                "scope": item["scope"],
                "layer": item["layer"],
                "cat": item["category"],
                "title": item["title"],
                "content": item["content"],
                "tokens": item["tokens"],
                "prio": item["priority"],
            },
        )
        session.execute(
            text(
                """
                INSERT INTO core_memory_versions (
                    id, memory_id, version_no, content, priority, is_enabled, change_reason
                ) VALUES (
                    :vid, :mid, 1, :content, :prio, 1, 'V1 系统初始化默认种子'
                )
                """
            ),
            {
                "vid": f"memv_seed_{idx + 1}",
                "mid": item["id"],
                "content": item["content"],
                "prio": item["priority"],
            },
        )


def _seed_default_vector_registries(session: Any) -> None:
    """幂等写入公开/私密双物理向量库默认 g1 注册元信息（仅当对应作用域无 ACTIVE 记录时）。"""
    defaults = [
        {
            "id": "vecreg_public_bge_m3_1024_g1",
            "scope": "PUBLIC_GROUP",
            "model_id": "BAAI/bge-m3",
            "dim": 1024,
            "gen": 1,
            "db_file": "kb_public_vec.db",
            "table_name": "vec_public_bge_m3_1024_g1",
        },
        {
            "id": "vecreg_private_bge_m3_1024_g1",
            "scope": "PRIVATE_OWNER",
            "model_id": "BAAI/bge-m3",
            "dim": 1024,
            "gen": 1,
            "db_file": "kb_private_vec.db",
            "table_name": "vec_private_bge_m3_1024_g1",
        },
    ]
    for item in defaults:
        session.execute(
            text(
                """
                INSERT INTO vector_index_registry (
                    id, visibility_scope, embed_model_id, embed_dim, index_generation,
                    vec_db_filename, table_name, backend_type, status, chunk_count
                )
                SELECT
                    :id, :scope, :model_id, :dim, :gen,
                    :db_file, :table_name, 'sqlite_vec', 'ACTIVE', 0
                WHERE NOT EXISTS (
                    SELECT 1 FROM vector_index_registry
                    WHERE visibility_scope = :scope AND status = 'ACTIVE'
                )
                """
            ),
            item,
        )


def _seed_default_model_providers(session: Any) -> None:
    """幂等写入四级默认模型 Provider 模板（严禁存真实密钥，仅记录环境变量名）。"""
    providers = [
        {
            "id": "prov_backup_economy",
            "provider_code": "backup_economy",
            "display_name": "通用备用经济模型",
            "tier": "ECONOMY_FREE",
            "base_url": "https://api.siliconflow.cn/v1",
            "model_name": "Qwen/Qwen2.5-7B-Instruct",
            "api_key_env_var": "BACKUP_LLM_API_KEY",
            "fallback_provider_id": None,
            "in_price": 0.5,
            "out_price": 1.5,
            "note": "经济层终极备用通道",
            "priority": 90,
        },
        {
            "id": "prov_zhipu_glm_flash",
            "provider_code": "zhipu_glm_flash",
            "display_name": "智谱 GLM-4-Flash (备用免费)",
            "tier": "ECONOMY_FREE",
            "base_url": "https://open.bigmodel.cn/api/paas/v4",
            "model_name": "glm-4-flash",
            "api_key_env_var": "ZHIPU_API_KEY",
            "fallback_provider_id": "prov_backup_economy",
            "in_price": 0.0,
            "out_price": 0.0,
            "note": "智谱免费轻量模型",
            "priority": 20,
        },
        {
            "id": "prov_siliconflow_qwen",
            "provider_code": "siliconflow_qwen",
            "display_name": "硅基流动 Qwen2.5-7B (主力免费)",
            "tier": "ECONOMY_FREE",
            "base_url": "https://api.siliconflow.cn/v1",
            "model_name": "Qwen/Qwen2.5-7B-Instruct",
            "api_key_env_var": "SILICONFLOW_API_KEY",
            "fallback_provider_id": "prov_zhipu_glm_flash",
            "in_price": 0.0,
            "out_price": 0.0,
            "note": "硅基流动免费/极低价模型",
            "priority": 10,
        },
        {
            "id": "prov_siliconflow_deepseek",
            "provider_code": "siliconflow_deepseek",
            "display_name": "硅基流动 DeepSeek-V3 (高智商备用)",
            "tier": "HIGH_IQ_ON_DEMAND",
            "base_url": "https://api.siliconflow.cn/v1",
            "model_name": "deepseek-ai/DeepSeek-V3",
            "api_key_env_var": "SILICONFLOW_API_KEY",
            "fallback_provider_id": None,
            "in_price": 2.0,
            "out_price": 8.0,
            "note": "高智商按需备用线路",
            "priority": 20,
        },
        {
            "id": "prov_deepseek_chat",
            "provider_code": "deepseek_chat",
            "display_name": "DeepSeek 官方主力",
            "tier": "HIGH_IQ_ON_DEMAND",
            "base_url": "https://api.deepseek.com/v1",
            "model_name": "deepseek-chat",
            "api_key_env_var": "DEEPSEEK_API_KEY",
            "fallback_provider_id": "prov_siliconflow_deepseek",
            "in_price": 2.0,
            "out_price": 8.0,
            "note": "按需用于复杂创作/多模态/技术顾问",
            "priority": 10,
        },
        {
            "id": "prov_siliconflow_bge_m3",
            "provider_code": "siliconflow_bge_m3",
            "display_name": "硅基流动 BAAI/bge-m3 向量模型",
            "tier": "EMBEDDING",
            "base_url": "https://api.siliconflow.cn/v1",
            "model_name": "BAAI/bge-m3",
            "api_key_env_var": "SILICONFLOW_API_KEY",
            "fallback_provider_id": None,
            "in_price": 0.0,
            "out_price": 0.0,
            "note": "1024维多语言检索嵌入模型",
            "priority": 10,
        },
        {
            "id": "prov_zhipu_vlm",
            "provider_code": "zhipu_glm_4v",
            "display_name": "智谱 GLM-4V-Flash 视觉模型",
            "tier": "VLM",
            "base_url": "https://open.bigmodel.cn/api/paas/v4",
            "model_name": "glm-4v-flash",
            "api_key_env_var": "ZHIPU_API_KEY",
            "fallback_provider_id": None,
            "in_price": 0.0,
            "out_price": 0.0,
            "note": "仅人工批准后用于图片/扫描件解析",
            "priority": 10,
        },
    ]
    for item in providers:
        session.execute(
            text(
                """
                INSERT OR IGNORE INTO model_providers (
                    id, provider_code, display_name, tier, base_url, model_name,
                    api_key_env_var, fallback_provider_id,
                    input_price_per_1m_cny, output_price_per_1m_cny,
                    free_quota_note, is_enabled, priority
                ) VALUES (
                    :id, :provider_code, :display_name, :tier, :base_url, :model_name,
                    :api_key_env_var, :fallback_provider_id,
                    :in_price, :out_price, :note, 1, :priority
                )
                """
            ),
            item,
        )


def bootstrap_databases(
    settings: Settings,
) -> tuple[CoreDatabaseManager, PublicVectorStore, PrivateVectorStore, dict[str, Any]]:
    """全量初始化三物理独立数据库并返回管理器实例与状态摘要。"""
    ensure_data_directories(settings)
    schema_path = resolve_schema_sql_path(settings.schema_sql_path)

    run_alembic_upgrade(settings.core_db_path, schema_path)
    core_db = CoreDatabaseManager(settings.core_db_path)
    seed_default_v1_context(core_db, settings)

    public_vec = PublicVectorStore(settings.db_dir)
    private_vec = PrivateVectorStore(settings.db_dir)

    summary = {
        "core": {
            **core_db.verify_pragmas(),
            **core_db.inspect_schema_objects(),
        },
        "public_vec": public_vec.health_check(),
        "private_vec": private_vec.health_check(),
    }
    return core_db, public_vec, private_vec, summary
