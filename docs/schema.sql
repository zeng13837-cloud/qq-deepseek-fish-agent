-- =============================================================================
-- 大肥鱼智能体系统 V1.0 核心数据库 Schema (core.db)
-- 对齐基线：docs/dafeiyu_v1_prd_baseline.md + docs/dafeiyu_v1_engineering_blueprint.md
-- 覆盖范围：六大域共 25 张核心表与虚表 + 安全门禁只读视图 (SQLite 3 + WAL + FULL + FTS5)
-- 分层标识说明：
--   [V1_ACTIVE]      V1.0 核心在用表/字段
--   [V2_V3_RESERVED] 为 V2 企业/个人拆库与 V3 多群多时期矩阵预留，V1 自动填默认值并在后台“演进面板”显性可见
-- =============================================================================

PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA foreign_keys = ON;

-- -----------------------------------------------------------------------------
-- 域 1：多维隔离与 V3 矩阵域 (3 张表)
-- -----------------------------------------------------------------------------

-- 1. 智能体定义表 [V1_ACTIVE: 默认1条 dafeiyu | V2_V3_RESERVED: 多Agent扩展]
CREATE TABLE IF NOT EXISTS agents (
    id              TEXT PRIMARY KEY,               -- 如 'agent_dafeiyu'
    code            TEXT NOT NULL UNIQUE,           -- 如 'dafeiyu'
    name            TEXT NOT NULL,                  -- 显示名，如 '大肥鱼'
    role_desc       TEXT NOT NULL DEFAULT '',
    persona_prompt  TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'PAUSED', 'ARCHIVED')),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);

-- 2. 群配置、时期状态、关注雷达与动态 Schema 表 [V1_ACTIVE + V2_V3_RESERVED]
CREATE TABLE IF NOT EXISTS group_profiles (
    id                      TEXT PRIMARY KEY,       -- profile_id，如 'prof_incubation_main'
    agent_id                TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    qq_group_id             TEXT,                   -- QQ 群号（纯私聊虚拟 profile 可为 NULL）
    group_name              TEXT NOT NULL,
    project_id              TEXT NOT NULL DEFAULT 'proj_default',        -- [V2_V3_RESERVED]
    active_phase            TEXT NOT NULL DEFAULT 'INCUBATION',          -- [V1_ACTIVE/P1] 当前时期：INCUBATION / EXECUTION / REVIEW
    inherited_phases_json   TEXT NOT NULL DEFAULT '[]',                  -- [P1/V3] 只读继承的历史时期列表 JSON
    scene_template          TEXT NOT NULL DEFAULT 'PROJECT_INCUBATION',  -- [V2_V3_RESERVED] 场景模板标识
    dynamic_schema_json     TEXT NOT NULL DEFAULT '{}',                  -- [FR-02] 动态扩展字段定义
    attention_radar_json    TEXT NOT NULL DEFAULT '{}',                  -- [FR-01] 关注主题/关键词/排除项配置
    at_trigger_mode         TEXT NOT NULL DEFAULT 'ALL_COOLDOWN' CHECK (at_trigger_mode IN ('ALL_COOLDOWN', 'MASTER_WHITELIST')),
    at_cooldown_sec         INTEGER NOT NULL DEFAULT 30,
    whitelist_qq_ids_json   TEXT NOT NULL DEFAULT '[]',
    auto_screen_enabled     INTEGER NOT NULL DEFAULT 0 CHECK (auto_screen_enabled IN (0, 1)),
    auto_screen_cron        TEXT NOT NULL DEFAULT '0 22 * * *',
    digest_brief_enabled    INTEGER NOT NULL DEFAULT 1 CHECK (digest_brief_enabled IN (0, 1)),
    digest_brief_cron       TEXT NOT NULL DEFAULT '0 21 * * *',
    bot_group_role          TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (bot_group_role IN ('OWNER', 'ADMIN', 'MEMBER', 'UNKNOWN')),
    last_backfill_msg_id    TEXT,                   -- 断点补拉水位线
    last_backfill_time      INTEGER,                -- Unix 秒级时间戳
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_group_profiles_agent_qq ON group_profiles(agent_id, qq_group_id) WHERE qq_group_id IS NOT NULL;

-- 3. 智能体知识库挂载权限矩阵 [V2_V3_RESERVED: 多群跨库授权与强隔离]
CREATE TABLE IF NOT EXISTS agent_kb_mount (
    id               TEXT PRIMARY KEY,
    agent_id         TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    profile_id       TEXT NOT NULL REFERENCES group_profiles(id) ON DELETE CASCADE,
    target_group_id  TEXT NOT NULL,
    target_phase     TEXT NOT NULL,
    visibility_scope TEXT NOT NULL CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    access_mode      TEXT NOT NULL DEFAULT 'READ_ONLY' CHECK (access_mode IN ('READ_WRITE', 'READ_ONLY')),
    is_enabled       INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_kb_mount ON agent_kb_mount(agent_id, profile_id, target_group_id, target_phase, visibility_scope);

-- -----------------------------------------------------------------------------
-- 域 2：身份锚定与不可变原始湖域 (3 张表) [V1_ACTIVE 核心主干]
-- -----------------------------------------------------------------------------

-- 4. 群友永久身份锚定表 [V1_ACTIVE]
CREATE TABLE IF NOT EXISTS member_identities (
    qq_user_id            TEXT PRIMARY KEY,         -- 不可变 QQ 号
    latest_nickname       TEXT NOT NULL DEFAULT '',
    nickname_history_json TEXT NOT NULL DEFAULT '[]', -- 历史昵称/名片变更轨迹
    custom_alias          TEXT,                     -- 主人在后台设置的永久备注名
    is_master             INTEGER NOT NULL DEFAULT 0 CHECK (is_master IN (0, 1)),
    first_seen_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    last_seen_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);

-- 5. 不可变原始消息湖 [V1_ACTIVE]
CREATE TABLE IF NOT EXISTS raw_messages (
    id                     TEXT PRIMARY KEY,
    agent_id               TEXT NOT NULL REFERENCES agents(id),
    profile_id             TEXT NOT NULL REFERENCES group_profiles(id),
    group_id               TEXT NOT NULL DEFAULT '', -- [V1 默认目标群或私聊]
    project_id             TEXT NOT NULL DEFAULT 'proj_default', -- [V2_V3_RESERVED]
    phase                  TEXT NOT NULL DEFAULT 'INCUBATION',   -- [V1 默认当前时期]
    visibility_scope       TEXT NOT NULL DEFAULT 'PUBLIC_GROUP' CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    source_type            TEXT NOT NULL CHECK (source_type IN ('QQ_GROUP', 'QQ_PRIVATE', 'WEB_UPLOAD', 'WEB_NOTE', 'BACKFILL')),
    onebot_message_id      TEXT,                     -- 协议端消息 ID（手工录入可为 NULL）
    sender_qq_id           TEXT REFERENCES member_identities(qq_user_id),
    sender_card_snapshot   TEXT NOT NULL DEFAULT '', -- 发送瞬间群名片快照
    reply_to_msg_id        TEXT,                     -- 引用回复父消息 onebot_message_id
    forward_root_id        TEXT,                     -- 合并转发根消息 ID
    raw_segments_json      TEXT NOT NULL DEFAULT '[]', -- 原子保留图文混排段顺序
    unpacked_cards_json    TEXT NOT NULL DEFAULT '[]', -- JSON 分享卡片解包摘要与真实 URL
    plain_text             TEXT NOT NULL DEFAULT '', -- 提取的纯文本（不可变）
    msg_timestamp          INTEGER NOT NULL,         -- 原始消息 Unix 时间戳
    is_recalled            INTEGER NOT NULL DEFAULT 0 CHECK (is_recalled IN (0, 1)),
    recalled_at            TEXT,
    is_system_command      INTEGER NOT NULL DEFAULT 0 CHECK (is_system_command IN (0, 1)), -- /预算 /群管 隔离标记
    is_local_noise         INTEGER NOT NULL DEFAULT 0 CHECK (is_local_noise IN (0, 1)),    -- 本地正则降噪（纯表情/+1等）
    status                 TEXT NOT NULL DEFAULT 'UNPROCESSED' CHECK (status IN (
        'UNPROCESSED', 'AI_SCREENED', 'IN_CLEANING', 'ARCHIVED_TO_KB', 'IGNORED_NOISE', 'DEFERRED'
    )),
    screen_batch_id        TEXT,
    screen_suggestion_json TEXT,                     -- 初筛建议摘要/标签（绝不覆写 plain_text）
    created_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_raw_msg_dedup ON raw_messages(visibility_scope, group_id, onebot_message_id) WHERE onebot_message_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_raw_msg_status_time ON raw_messages(group_id, status, msg_timestamp);
CREATE INDEX IF NOT EXISTS idx_raw_msg_scope_status_time ON raw_messages(visibility_scope, status, msg_timestamp);
CREATE INDEX IF NOT EXISTS idx_raw_msg_sender ON raw_messages(sender_qq_id);

-- 6. 原始附件池 [V1_ACTIVE]（0-Token 防裂图落盘、SHA256/URL 去重、先存后审与费用预估）
CREATE TABLE IF NOT EXISTS raw_attachments (
    id                  TEXT PRIMARY KEY,
    raw_message_id      TEXT REFERENCES raw_messages(id) ON DELETE SET NULL,
    agent_id            TEXT NOT NULL REFERENCES agents(id),
    profile_id          TEXT NOT NULL REFERENCES group_profiles(id),
    group_id            TEXT NOT NULL DEFAULT '',
    project_id          TEXT NOT NULL DEFAULT 'proj_default', -- [V2_V3_RESERVED]
    phase               TEXT NOT NULL DEFAULT 'INCUBATION',
    visibility_scope    TEXT NOT NULL DEFAULT 'PUBLIC_GROUP' CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    attachment_type     TEXT NOT NULL CHECK (attachment_type IN (
        'IMAGE', 'DOCUMENT', 'LINK', 'JSON_CARD', 'FORWARD_BUNDLE', 'AUDIO_PLACEHOLDER', 'VIDEO_PLACEHOLDER'
    )),
    sha256_hash         TEXT,                       -- 文件级 SHA-256 去重
    normalized_url      TEXT,                       -- 链接级规范化 URL 去重
    original_filename   TEXT NOT NULL DEFAULT '',
    mime_type           TEXT NOT NULL DEFAULT '',
    file_size_bytes     INTEGER NOT NULL DEFAULT 0,
    local_rel_path      TEXT,                       -- 相对 raw_attachments/ 路径（超限仅存元数据则为 NULL）
    download_status     TEXT NOT NULL DEFAULT 'PENDING' CHECK (download_status IN (
        'PENDING', 'DOWNLOADED', 'SKIPPED_TOO_LARGE', 'FAILED', 'METADATA_ONLY'
    )),
    parse_status        TEXT NOT NULL DEFAULT 'UNPARSED' CHECK (parse_status IN (
        'UNPARSED', 'ESTIMATED', 'PARSING', 'PARSED', 'ANTI_CRAWL_FAILED', 'MANUAL_PASTED'
    )),
    is_scanned_pdf      INTEGER NOT NULL DEFAULT 0 CHECK (is_scanned_pdf IN (0, 1)),
    scanned_page_ratio  REAL NOT NULL DEFAULT 0.0,
    estimated_tokens    INTEGER NOT NULL DEFAULT 0,
    estimated_cost_cny  REAL NOT NULL DEFAULT 0.0,
    extracted_text_md   TEXT,                       -- 解析后或防爬手工粘贴的正文
    parse_error         TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_raw_att_sha256 ON raw_attachments(sha256_hash) WHERE sha256_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_raw_att_url ON raw_attachments(normalized_url) WHERE normalized_url IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_raw_att_msg ON raw_attachments(raw_message_id);

-- -----------------------------------------------------------------------------
-- 域 3：知识库真相源与影子重索引域 (5 张表与虚表 + 1 安全视图)
-- -----------------------------------------------------------------------------

-- 7. 知识库文档真相源 [V1_ACTIVE 核心主干]
CREATE TABLE IF NOT EXISTS kb_documents (
    id                      TEXT PRIMARY KEY,
    agent_id                TEXT NOT NULL REFERENCES agents(id),
    profile_id              TEXT NOT NULL REFERENCES group_profiles(id),
    group_id                TEXT NOT NULL DEFAULT '',
    project_id              TEXT NOT NULL DEFAULT 'proj_default', -- [V2_V3_RESERVED]
    phase                   TEXT NOT NULL DEFAULT 'INCUBATION',
    visibility_scope        TEXT NOT NULL CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    doc_kind                TEXT NOT NULL CHECK (doc_kind IN (
        'INSIGHT_CARD', 'PRIVATE_NOTE', 'TOPIC_DIGEST', 'DOC_ARCHIVE', 'CONSENSUS_NOTE', 'CREATION_DRAFT'
    )),
    parent_doc_id           TEXT REFERENCES kb_documents(id) ON DELETE CASCADE, -- PRIVATE_NOTE 指向公开主文档
    title                   TEXT NOT NULL,
    content_md              TEXT NOT NULL DEFAULT '',
    auto_saved_draft_json   TEXT,                   -- FR-03 浏览器刷新防丢暂存
    topic_name              TEXT NOT NULL DEFAULT '',
    tags_json               TEXT NOT NULL DEFAULT '[]',
    maturity_status         TEXT NOT NULL DEFAULT 'EMERGING' CHECK (maturity_status IN (
        'EMERGING', 'DISCUSSING', 'TO_VERIFY', 'ADOPTED', 'DISCARDED'
    )),
    dynamic_metadata_json   TEXT NOT NULL DEFAULT '{}', -- FR-02 扩展动态字段（痛点/反驳/附件等）
    proposer_qq_id          TEXT REFERENCES member_identities(qq_user_id),
    source_raw_msg_ids_json TEXT NOT NULL DEFAULT '[]', -- 一键穿透原始消息 ID 列表
    source_att_ids_json     TEXT NOT NULL DEFAULT '[]', -- 关联原始附件 ID 列表
    sync_external_enabled   INTEGER NOT NULL DEFAULT 1 CHECK (sync_external_enabled IN (0, 1)), -- 单条外推开关
    pipeline_step           INTEGER NOT NULL DEFAULT 3 CHECK (pipeline_step BETWEEN 1 AND 5),     -- 5步进度条
    chunk_strategy_id       TEXT NOT NULL DEFAULT 'default_paragraph',
    chunk_strategy_version  TEXT NOT NULL DEFAULT 'v1',
    status                  TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN (
        'DRAFT', 'PUBLISHED', 'DEPRECATED', 'RECYCLE_BIN'
    )),
    superseded_by_doc_id    TEXT REFERENCES kb_documents(id) ON DELETE SET NULL,
    deprecated_reason       TEXT,
    current_version         INTEGER NOT NULL DEFAULT 1,
    deleted_at              TEXT,
    purge_after_at          TEXT,                   -- 回收站 30 天自动到期硬清参考时间
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_kb_docs_scope_status ON kb_documents(visibility_scope, status, doc_kind);
CREATE INDEX IF NOT EXISTS idx_kb_docs_parent ON kb_documents(parent_doc_id);
CREATE INDEX IF NOT EXISTS idx_kb_docs_recycle_purge ON kb_documents(status, purge_after_at) WHERE status = 'RECYCLE_BIN';

-- 安全门禁只读视图：群聊公开检索通道仅允许读取此视图，物理级杜绝漏写 visibility_scope/status 过滤条件
CREATE VIEW IF NOT EXISTS v_public_published_docs AS
SELECT
    id, agent_id, profile_id, group_id, project_id, phase,
    doc_kind, title, content_md, topic_name, tags_json,
    maturity_status, dynamic_metadata_json, proposer_qq_id,
    source_raw_msg_ids_json, created_at, updated_at
FROM kb_documents
WHERE visibility_scope = 'PUBLIC_GROUP'
  AND status = 'PUBLISHED'
  AND doc_kind != 'PRIVATE_NOTE';

-- 8. 文档版本快照表 [V1_ACTIVE/P0-Beta]
CREATE TABLE IF NOT EXISTS kb_doc_versions (
    id               TEXT PRIMARY KEY,
    doc_id           TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
    version_no       INTEGER NOT NULL,
    title            TEXT NOT NULL,
    content_md       TEXT NOT NULL,
    visibility_scope TEXT NOT NULL,
    change_summary   TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_kb_doc_version ON kb_doc_versions(doc_id, version_no);

-- 9. 文档切片表 [V1_ACTIVE 核心主干]
CREATE TABLE IF NOT EXISTS kb_chunks (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT, -- sqlite-vec rowid 直接映射整型主键
    chunk_uid              TEXT NOT NULL UNIQUE,
    doc_id                 TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
    agent_id               TEXT NOT NULL,
    profile_id             TEXT NOT NULL,
    group_id               TEXT NOT NULL DEFAULT '',
    project_id             TEXT NOT NULL DEFAULT 'proj_default', -- [V2_V3_RESERVED]
    phase                  TEXT NOT NULL DEFAULT 'INCUBATION',
    visibility_scope       TEXT NOT NULL CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    chunk_index            INTEGER NOT NULL,
    content                TEXT NOT NULL,
    tokenized_content      TEXT NOT NULL DEFAULT '', -- jieba 分词后文本，供 FTS5 索引
    token_count            INTEGER NOT NULL DEFAULT 0,
    chunk_strategy_version TEXT NOT NULL DEFAULT 'v1',
    char_start             INTEGER NOT NULL DEFAULT 0,
    char_end               INTEGER NOT NULL DEFAULT 0,
    is_active              INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc ON kb_chunks(doc_id, is_active);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_scope ON kb_chunks(visibility_scope, is_active);

-- 10. 中文全文检索虚表 (FTS5) + 删除兜底清理触发器 [V1_ACTIVE 核心主干]
CREATE VIRTUAL TABLE IF NOT EXISTS kb_chunks_fts USING fts5(
    chunk_id UNINDEXED,
    doc_id UNINDEXED,
    visibility_scope UNINDEXED,
    tokenized_content,
    tokenize = 'unicode61'
);

CREATE TRIGGER IF NOT EXISTS trg_kb_chunks_after_delete
AFTER DELETE ON kb_chunks
BEGIN
    DELETE FROM kb_chunks_fts WHERE chunk_id = OLD.id;
END;

-- 11. 维度兼容的影子重索引注册表 [V1_ACTIVE/P1]
CREATE TABLE IF NOT EXISTS vector_index_registry (
    id                 TEXT PRIMARY KEY,
    visibility_scope   TEXT NOT NULL CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    embed_model_id     TEXT NOT NULL,               -- 如 'BAAI/bge-m3'
    embed_dim          INTEGER NOT NULL,            -- 如 1024
    index_generation   INTEGER NOT NULL,            -- 递增代次 g1, g2...
    vec_db_filename    TEXT NOT NULL,               -- 'kb_public_vec.db' 或 'kb_private_vec.db'
    table_name         TEXT NOT NULL,               -- 如 'vec_public_bge_m3_1024_g1'
    backend_type       TEXT NOT NULL DEFAULT 'sqlite_vec' CHECK (backend_type IN ('sqlite_vec', 'numpy_blob')),
    status             TEXT NOT NULL DEFAULT 'BUILDING' CHECK (status IN ('BUILDING', 'ACTIVE', 'RETIRED')),
    chunk_count        INTEGER NOT NULL DEFAULT 0,
    estimated_cost_cny REAL NOT NULL DEFAULT 0.0,
    activated_at       TEXT,
    created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_vec_reg_table ON vector_index_registry(vec_db_filename, table_name);
CREATE UNIQUE INDEX IF NOT EXISTS uq_vec_reg_active_scope ON vector_index_registry(visibility_scope) WHERE status = 'ACTIVE';

-- -----------------------------------------------------------------------------
-- 域 4：多方法永久记忆与短期窗域 (5 张表)
-- -----------------------------------------------------------------------------

-- 12. L0/L1 生效核心记忆与动态 SOP 表 [V1_ACTIVE]
CREATE TABLE IF NOT EXISTS core_memories (
    id               TEXT PRIMARY KEY,
    agent_id         TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    profile_id       TEXT REFERENCES group_profiles(id) ON DELETE CASCADE,
    group_id         TEXT NOT NULL DEFAULT '',
    project_id       TEXT NOT NULL DEFAULT 'proj_default', -- [V2_V3_RESERVED]
    phase            TEXT NOT NULL DEFAULT 'INCUBATION',
    visibility_scope TEXT NOT NULL DEFAULT 'PRIVATE_OWNER' CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    memory_layer     TEXT NOT NULL CHECK (memory_layer IN ('L0_CORE', 'L1_PROFILE', 'L1_SOP')),
    category         TEXT NOT NULL CHECK (category IN ('PERSONA', 'PRIVACY_RULE', 'OWNER_PREF', 'MEMBER_PORTRAIT', 'SOP_RULE')),
    title            TEXT NOT NULL,
    content          TEXT NOT NULL,
    token_count      INTEGER NOT NULL DEFAULT 0,      -- 用于 L0 <= 800 Tokens 硬限校验
    priority         INTEGER NOT NULL DEFAULT 100,
    is_enabled       INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
    source_ref       TEXT NOT NULL DEFAULT '',
    current_version  INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_core_mem_layer ON core_memories(agent_id, memory_layer, is_enabled);

-- 13. 核心记忆版本快照表 [V1_ACTIVE/P0-Beta: 支持一键回滚历史任意版本]
CREATE TABLE IF NOT EXISTS core_memory_versions (
    id            TEXT PRIMARY KEY,
    memory_id     TEXT NOT NULL REFERENCES core_memories(id) ON DELETE CASCADE,
    version_no    INTEGER NOT NULL,
    content       TEXT NOT NULL,
    priority      INTEGER NOT NULL,
    is_enabled    INTEGER NOT NULL,
    change_reason TEXT NOT NULL DEFAULT '',
    snapshot_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_core_mem_ver ON core_memory_versions(memory_id, version_no);

-- 14. 记忆变更与 /纠偏 现场提案箱 [V1_ACTIVE/P1]
CREATE TABLE IF NOT EXISTS memory_proposals (
    id                     TEXT PRIMARY KEY,
    agent_id               TEXT NOT NULL REFERENCES agents(id),
    profile_id             TEXT NOT NULL REFERENCES group_profiles(id),
    group_id               TEXT NOT NULL DEFAULT '',
    phase                  TEXT NOT NULL DEFAULT 'INCUBATION',
    proposal_source        TEXT NOT NULL CHECK (proposal_source IN ('AI_EXTRACTED', 'CHAT_CORRECTION', 'WEB_LOG_FEEDBACK')),
    target_memory_id       TEXT REFERENCES core_memories(id) ON DELETE SET NULL,
    proposed_layer         TEXT NOT NULL DEFAULT 'L1_SOP',
    proposed_category      TEXT NOT NULL DEFAULT 'SOP_RULE',
    proposed_title         TEXT NOT NULL,
    proposed_content       TEXT NOT NULL,
    conflict_memory_id     TEXT REFERENCES core_memories(id) ON DELETE SET NULL,
    conflict_summary       TEXT,                    -- 冲突比对说明（前端标红对照）
    original_query         TEXT,
    original_answer        TEXT,
    retrieved_context_json TEXT,                    -- 纠偏送回时的命中切片现场
    status                 TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
        'PENDING', 'ACCEPTED', 'MODIFIED_ACCEPTED', 'MERGED', 'REJECTED'
    )),
    reviewed_at            TEXT,
    created_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_mem_prop_status ON memory_proposals(status, created_at);

-- 15. 短期工作记忆滑动窗表 [V1_ACTIVE 核心主干: 群/私按行物理隔离]
CREATE TABLE IF NOT EXISTS short_term_sessions (
    id               TEXT PRIMARY KEY,
    agent_id         TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    session_type     TEXT NOT NULL CHECK (session_type IN ('QQ_GROUP', 'QQ_PRIVATE', 'WEB_COPILOT', 'WEB_ARCHITECT')),
    session_key      TEXT NOT NULL UNIQUE,          -- 如 'QQ_GROUP:112233445' vs 'QQ_PRIVATE:987654321'
    visibility_scope TEXT NOT NULL CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    messages_json    TEXT NOT NULL DEFAULT '[]',    -- 最近 10~20 条滑动窗
    last_active_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);

-- 16. 轻量实体关联预留表 [V2_V3_RESERVED: 人物/灵感/阶段/附件/专题图谱底座]
CREATE TABLE IF NOT EXISTS entity_relations (
    id               TEXT PRIMARY KEY,
    agent_id         TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    group_id         TEXT NOT NULL DEFAULT '',
    project_id       TEXT NOT NULL DEFAULT 'proj_default',
    phase            TEXT NOT NULL DEFAULT 'INCUBATION',
    visibility_scope TEXT NOT NULL CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    src_type         TEXT NOT NULL CHECK (src_type IN ('PERSON', 'INSIGHT', 'PHASE', 'ATTACHMENT', 'TOPIC')),
    src_id           TEXT NOT NULL,
    relation_type    TEXT NOT NULL,
    dst_type         TEXT NOT NULL CHECK (dst_type IN ('PERSON', 'INSIGHT', 'PHASE', 'ATTACHMENT', 'TOPIC')),
    dst_id           TEXT NOT NULL,
    weight           REAL NOT NULL DEFAULT 1.0,
    metadata_json    TEXT NOT NULL DEFAULT '{}',
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_entity_rel_src ON entity_relations(src_type, src_id, visibility_scope);
CREATE INDEX IF NOT EXISTS idx_entity_rel_dst ON entity_relations(dst_type, dst_id, visibility_scope);

-- -----------------------------------------------------------------------------
-- 域 5：群务台账、限时确认与冻结风控域 (3 张表)
-- -----------------------------------------------------------------------------

-- 17. 结构化群待办（To-Do）全生命周期台账 [V1_ACTIVE]
CREATE TABLE IF NOT EXISTS todos (
    id                TEXT PRIMARY KEY,
    agent_id          TEXT NOT NULL REFERENCES agents(id),
    profile_id        TEXT NOT NULL REFERENCES group_profiles(id),
    group_id          TEXT NOT NULL DEFAULT '',
    project_id        TEXT NOT NULL DEFAULT 'proj_default', -- [V2_V3_RESERVED]
    phase             TEXT NOT NULL DEFAULT 'INCUBATION',
    visibility_scope  TEXT NOT NULL DEFAULT 'PUBLIC_GROUP' CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    title             TEXT NOT NULL,
    description       TEXT NOT NULL DEFAULT '',
    assignee_qq_id    TEXT REFERENCES member_identities(qq_user_id),
    status            TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'IN_PROGRESS', 'DONE', 'CANCELLED')),
    due_at            TEXT,
    source_raw_msg_id TEXT REFERENCES raw_messages(id) ON DELETE SET NULL,
    reminded_count    INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_todos_group_status ON todos(group_id, status);

-- 18. 群务提案与 5 分钟限时二次确认工单表 [V1_ACTIVE/P0-Beta]
CREATE TABLE IF NOT EXISTS group_action_proposals (
    id               TEXT PRIMARY KEY,
    agent_id         TEXT NOT NULL REFERENCES agents(id),
    profile_id       TEXT NOT NULL REFERENCES group_profiles(id),
    group_id         TEXT NOT NULL,
    action_type      TEXT NOT NULL CHECK (action_type IN (
        'SET_ESSENCE', 'PUBLISH_ANNOUNCEMENT', 'GROUP_INTRO_DRAFT',
        'EXPORT_CONSENSUS_DOC', 'ORGANIZE_GROUP_FILES', 'DELETE_GROUP_FILE'
    )),
    confirm_code     TEXT NOT NULL,                 -- 如 '#T03'
    payload_json     TEXT NOT NULL DEFAULT '{}',    -- 目标对象、影响范围与草稿正文
    trigger_source   TEXT NOT NULL CHECK (trigger_source IN ('MANUAL', 'SCHEDULED_P1', 'MASTER_CMD')),
    status           TEXT NOT NULL DEFAULT 'PENDING_CONFIRM' CHECK (status IN (
        'DRAFT', 'PENDING_CONFIRM', 'EXECUTED', 'FALLBACK_MANUAL', 'EXPIRED', 'CANCELLED'
    )),
    expires_at       TEXT NOT NULL,                 -- 默认创建后 +5 分钟自动失效
    executed_at      TEXT,
    execution_result TEXT,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_gap_confirm ON group_action_proposals(confirm_code, status, expires_at);

-- 19. 硬风控与秩序执法规则表 [V2_V3_RESERVED: V1 冻结禁用]
CREATE TABLE IF NOT EXISTS moderation_rules (
    id             TEXT PRIMARY KEY,
    agent_id       TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    profile_id     TEXT NOT NULL REFERENCES group_profiles(id) ON DELETE CASCADE,
    group_id       TEXT NOT NULL,
    rule_type      TEXT NOT NULL CHECK (rule_type IN ('NEW_MEMBER', 'AD_SPAM', 'BANNED_WORD', 'FLOOD')),
    risk_level     TEXT NOT NULL DEFAULT 'MEDIUM' CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    action_mode    TEXT NOT NULL DEFAULT 'DISABLED_V1' CHECK (action_mode IN ('DISABLED_V1', 'ALERT_MASTER_CONFIRM', 'AUTO_ENFORCE')),
    config_json    TEXT NOT NULL DEFAULT '{}',
    is_enabled     INTEGER NOT NULL DEFAULT 0 CHECK (is_enabled IN (0, 1)), -- V1 默认强禁
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);

-- -----------------------------------------------------------------------------
-- 域 6：外部同步、异步队列与 FinOps 域 (6 张表)
-- -----------------------------------------------------------------------------

-- 20. 外部知识资产单向映射表 [V1_ACTIVE: Local Markdown / P1: 飞书双 Wiki]
CREATE TABLE IF NOT EXISTS external_sync_mappings (
    id                TEXT PRIMARY KEY,
    doc_id            TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
    adapter_name      TEXT NOT NULL CHECK (adapter_name IN ('local_markdown', 'feishu_wiki')),
    visibility_scope  TEXT NOT NULL CHECK (visibility_scope IN ('PUBLIC_GROUP', 'PRIVATE_OWNER')),
    external_space_id TEXT NOT NULL DEFAULT '',     -- 飞书 Space ID 或 本地 vault 子目录
    external_node_id  TEXT NOT NULL DEFAULT '',     -- feishu_node_token 或相对 .md 路径
    sync_status       TEXT NOT NULL DEFAULT 'PENDING' CHECK (sync_status IN ('PENDING', 'SYNCED', 'FAILED', 'DELETED')),
    last_synced_hash  TEXT NOT NULL DEFAULT '',
    last_error        TEXT,
    retry_count       INTEGER NOT NULL DEFAULT 0,
    synced_at         TEXT,
    updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ext_sync_doc_adapter ON external_sync_mappings(doc_id, adapter_name);

-- 21. SQLite 持久化异步任务队列表 [V1_ACTIVE]
CREATE TABLE IF NOT EXISTS async_jobs (
    id            TEXT PRIMARY KEY,
    job_type      TEXT NOT NULL CHECK (job_type IN (
        'PARSE_ATTACHMENT', 'INITIAL_SCREEN', 'SHADOW_REINDEX',
        'EXPORT_SYNC', 'DAILY_BACKUP', 'SCHEDULED_BRIEF', 'GROUP_PROPOSAL_GEN'
    )),
    payload_json  TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'QUEUED' CHECK (status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')),
    progress_pct  INTEGER NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
    attempts      INTEGER NOT NULL DEFAULT 0,
    max_attempts  INTEGER NOT NULL DEFAULT 3,
    next_run_at   TEXT,
    error_message TEXT,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_async_jobs_poll ON async_jobs(status, next_run_at);

-- 22. 模型 Provider、主备 Failover 与可编单价配置表 [V1_ACTIVE: 严禁存真实密钥]
CREATE TABLE IF NOT EXISTS model_providers (
    id                      TEXT PRIMARY KEY,
    provider_code           TEXT NOT NULL UNIQUE,   -- 如 'siliconflow_qwen', 'deepseek_chat'
    display_name            TEXT NOT NULL,
    tier                    TEXT NOT NULL CHECK (tier IN ('ECONOMY_FREE', 'HIGH_IQ_ON_DEMAND', 'EMBEDDING', 'VLM')),
    base_url                TEXT NOT NULL,
    model_name              TEXT NOT NULL,
    api_key_env_var         TEXT NOT NULL,          -- 仅存环境变量名，如 'SILICONFLOW_API_KEY'
    fallback_provider_id    TEXT REFERENCES model_providers(id) ON DELETE SET NULL,
    input_price_per_1m_cny  REAL NOT NULL DEFAULT 0.0,
    output_price_per_1m_cny REAL NOT NULL DEFAULT 0.0,
    free_quota_note         TEXT NOT NULL DEFAULT '',
    is_enabled              INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
    priority                INTEGER NOT NULL DEFAULT 100,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);

-- 23. FinOps 六大模块全口径调用流水表 [V1_ACTIVE]
CREATE TABLE IF NOT EXISTS finops_usage_logs (
    id                TEXT PRIMARY KEY,
    agent_id          TEXT NOT NULL,
    group_id          TEXT NOT NULL DEFAULT '',
    module_name       TEXT NOT NULL CHECK (module_name IN (
        'SCREENING', 'MULTIMODAL_PARSE', 'EMBEDDING', 'REINDEX', 'QA_CREATION', 'TECH_ADVISOR'
    )),
    provider_id       TEXT REFERENCES model_providers(id) ON DELETE SET NULL,
    model_name        TEXT NOT NULL,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens      INTEGER NOT NULL DEFAULT 0,
    cost_cny          REAL NOT NULL DEFAULT 0.0,
    usage_source      TEXT NOT NULL CHECK (usage_source IN ('API_EXACT', 'ESTIMATED')),
    status            TEXT NOT NULL CHECK (status IN (
        'SUCCESS', 'FAILOVER_SWITCHED', 'HTTP_429_LIMIT', 'API_ERROR', 'BUDGET_BLOCKED'
    )),
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    budget_date_cst   TEXT NOT NULL,                -- UTC+8 日期 YYYY-MM-DD
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_finops_date_mod ON finops_usage_logs(budget_date_cst, module_name);

-- 24. 三道保险丝日预算与熔断状态表 [V1_ACTIVE: UTC+8 00:00 自动归零]
CREATE TABLE IF NOT EXISTS finops_daily_budget (
    budget_date_cst          TEXT PRIMARY KEY,      -- 北京时间 YYYY-MM-DD
    default_amount_limit_cny REAL NOT NULL DEFAULT 1.00,
    default_token_limit      INTEGER NOT NULL DEFAULT 500000,
    temp_extra_amount_cny    REAL NOT NULL DEFAULT 0.00, -- 仅当日有效的临时追加额度
    temp_extra_token_limit   INTEGER NOT NULL DEFAULT 0,
    per_call_token_cap       INTEGER NOT NULL DEFAULT 32000,
    spent_amount_cny         REAL NOT NULL DEFAULT 0.0,
    spent_tokens             INTEGER NOT NULL DEFAULT 0,
    is_tripped               INTEGER NOT NULL DEFAULT 0 CHECK (is_tripped IN (0, 1)),
    tripped_reason           TEXT,
    tripped_at               TEXT,
    updated_at               TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);

-- 25. RAG 调试台黄金测试题集 [V1_ACTIVE/P0-Beta]
CREATE TABLE IF NOT EXISTS golden_queries (
    id                     TEXT PRIMARY KEY,
    agent_id               TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    group_id               TEXT NOT NULL DEFAULT '',
    title                  TEXT NOT NULL,
    query_text             TEXT NOT NULL,
    search_scope           TEXT NOT NULL DEFAULT 'ALL' CHECK (search_scope IN ('PUBLIC_ONLY', 'PRIVATE_ONLY', 'ALL')),
    expected_doc_ids_json  TEXT NOT NULL DEFAULT '[]',
    expected_keywords_json TEXT NOT NULL DEFAULT '[]',
    last_run_score         REAL,
    last_run_detail_json   TEXT,
    last_run_at            TEXT,
    created_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);

-- 26. QQ 空间图文说说发布与确认台账表 [V1_EXT]
CREATE TABLE IF NOT EXISTS qzone_posts (
    id               TEXT PRIMARY KEY,
    agent_id         TEXT NOT NULL REFERENCES agents(id),
    profile_id       TEXT NOT NULL REFERENCES group_profiles(id),
    confirm_code     TEXT NOT NULL,                 -- 如 '#Q01'
    source_channel   TEXT NOT NULL CHECK (source_channel IN ('QQ_PRIVATE', 'WEB_ADMIN')),
    source_prompt    TEXT NOT NULL DEFAULT '',    -- 主人原始指令或需求摘要
    content_text     TEXT NOT NULL DEFAULT '',    -- 拟发表或已发布的脱敏正文
    media_paths_json TEXT NOT NULL DEFAULT '[]',    -- 相对 qzone_media/ 路径列表（最多 9 张）
    visibility_mode  TEXT NOT NULL DEFAULT 'SELF_ONLY' CHECK (visibility_mode IN ('SELF_ONLY', 'FRIENDS_ALL')),
    freedom_mode     TEXT NOT NULL CHECK (freedom_mode IN ('DISABLED', 'CONFIRM_REQUIRED', 'OWNER_DIRECT_ALLOWED')),
    ai_rewritten     INTEGER NOT NULL DEFAULT 0 CHECK (ai_rewritten IN (0, 1)),
    status           TEXT NOT NULL DEFAULT 'PENDING_CONFIRM' CHECK (status IN (
        'DRAFT', 'PENDING_CONFIRM', 'PUBLISHING', 'PUBLISHED', 'FALLBACK_MANUAL', 'EXPIRED', 'CANCELLED', 'FAILED'
    )),
    qzone_tid        TEXT NOT NULL DEFAULT '',
    error_message    TEXT,
    expires_at       TEXT,
    published_at     TEXT,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+08:00', 'now', '+8 hours'))
);
CREATE INDEX IF NOT EXISTS idx_qzone_posts_confirm ON qzone_posts(confirm_code, status, expires_at);
CREATE INDEX IF NOT EXISTS idx_qzone_posts_status_time ON qzone_posts(status, created_at);

-- =============================================================================
-- 配套物理隔离双向量库动态 DDL 契约参考（独立文件，严禁合并进 core.db）
-- =============================================================================
-- 1) data/db/kb_public_vec.db  (QQ群聊仅挂载此库):
--    CREATE VIRTUAL TABLE IF NOT EXISTS vec_public_bge_m3_1024_g1 USING vec0(
--        chunk_id INTEGER PRIMARY KEY,
--        embedding FLOAT[1024]
--    );
-- 2) data/db/kb_private_vec.db (仅主人私聊与Web后台挂载):
--    CREATE VIRTUAL TABLE IF NOT EXISTS vec_private_bge_m3_1024_g1 USING vec0(
--        chunk_id INTEGER PRIMARY KEY,
--        embedding FLOAT[1024]
--    );
-- 3) 兜底兼容表结构（当 VectorStoreInterface 切换为 numpy_blob 模式时启用）:
--    CREATE TABLE IF NOT EXISTS vec_blob_public_bge_m3_1024_g1 (
--        chunk_id INTEGER PRIMARY KEY,
--        embedding_blob BLOB NOT NULL
--    );
