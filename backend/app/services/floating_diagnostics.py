"""Phase 12 全站悬浮智能体 0-Token 只读诊断与数据治理盘点引擎。

严守 V2.0 代码铁律：
- 0-Token 纯本地模块（代码铁律 #2）：严禁 import openai/httpx/requests/FinOpsGateway 等任何网络与大模型客户端；
- 严格只读：仅对 core.db 与双物理向量库执行 SELECT 查询，严禁在诊断或盘点路径修改任何业务表；
- 强制四段式排障：无论故障来源，统一输出 ①具体位置(表/目录) ②卡点环节 ③真实报错根因 ④一键修复操作与跳转路由。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.vectors import PrivateVectorStore, PublicVectorStore
from app.pipeline.text_utils import now_cst_iso

_CST = timezone(timedelta(hours=8))

_SENSITIVE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-[A-Za-z0-9_-]{8,}"), "[已脱敏_API_KEY]"),
    (re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*\S+"), r"\1=[已脱敏]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{8,}"), "Bearer [已脱敏_TOKEN]"),
    (re.compile(r"(?i)(siliconflow|deepseek|dashscope|zhipuai)[^\s]{0,20}key[^\s]{0,20}"), "[已脱敏_KEY_REF]"),
)

_PAGE_GUIDES: dict[str, dict[str, Any]] = {
    "/": {
        "title": "控制台总览",
        "purpose": "查看每日 FinOps 预算进度、机器人在线状态与核心知识指标。",
        "steps": [
            "先检查顶部 FinOps 预算与熔断状态，确认未触发日限额；",
            "如遇到卡片或长截图未入库，前往收件箱或知识库查看卡点；",
            "想要理解检索召回与向量效果，点击进入【专业白盒实验室】实操调试。",
        ],
        "actions": [
            {"label": "打开白盒实验室", "route": "/lab", "kind": "navigate"},
            {"label": "查看预算与熔断", "route": "/finops", "kind": "navigate"},
        ],
    },
    "/inbox": {
        "title": "多模态收件箱与原始湖",
        "purpose": "查看 QQ 群聊消息、卡片解包结果、附件下载解析状态及防爬降级待补录队列。",
        "steps": [
            "筛选状态为 UNPROCESSED 或 FAILED 的消息/附件定位未处理项；",
            "遇到登录墙/403 防爬卡片，可点击【手动补录正文/截图】完成安全入库；",
            "确认清洗规则无误后触发批量入库。",
        ],
        "actions": [
            {"label": "定位收件箱积压", "route": "/inbox", "kind": "navigate"},
        ],
    },
    "/kb": {
        "title": "双轨知识资产库",
        "purpose": "管理已发布、草稿与废弃文档，查看公开/私密双轨物理隔离与实体图谱关联。",
        "steps": [
            "确认文档 status 为 PUBLISHED 且 visibility_scope 归属正确；",
            "若文档长期停留在 DRAFT，检查切片与向量化是否完成；",
            "可在文档详情页查看同轨实体关系脉络。",
        ],
        "actions": [
            {"label": "查看知识库文档", "route": "/kb", "kind": "navigate"},
            {"label": "用 X 光机透视链路", "route": "/lab", "kind": "navigate"},
        ],
    },
    "/lab": {
        "title": "四合一专业白盒实验室",
        "purpose": "以 70% RAG/数据库工程 + 30% Agent/DL 直觉为核心，Zero Mock 透视真实系统。",
        "steps": [
            "模块① 全链路 X 光显微镜：选中一条真实文档/消息，查看 5 节点变换与库表落点；",
            "模块② 控制变量对照沙盒：调节 vec_weight/bm25_weight 与 RRF 精排，观察黄金测试集分数 Delta；",
            "模块③ 真实病例诊断：直接调参修复低分黄金题或 /纠偏现场；",
            "模块④ Agent 决策回放与深度学习余弦/窗口直觉可视化。",
        ],
        "actions": [
            {"label": "刷新实验室候选样本", "route": "/lab", "kind": "navigate"},
        ],
    },
    "/arsenal": {
        "title": "GitHub 开源项目军火库",
        "purpose": "零遗漏解析推荐 Markdown 文档中的所有仓库条目，增量合并笔记并生成对比矩阵。",
        "steps": [
            "上传或导入开源推荐 MD 后，核对 parser 提取条目总数是否与原文 100% 一致；",
            "检查 async_jobs 任务队列确认分批补全是否全部 COMPLETED；",
            "通过对比矩阵筛选 #待调研 / #已试用 项目。",
        ],
        "actions": [
            {"label": "进入军火库管理", "route": "/arsenal", "kind": "navigate"},
        ],
    },
    "/finops": {
        "title": "FinOps 成本护栏与熔断面板",
        "purpose": "监控每日 Token/金额消耗、模型路由档位与 429 熔断保护。",
        "steps": [
            "若看到 BUDGET_TRIPPED，可先切换为 0-Token RRF 精排与断网诊断模式；",
            "确认模型供应商配置与每日限额设置后恢复调用。",
        ],
        "actions": [
            {"label": "前往 FinOps 面板", "route": "/finops", "kind": "navigate"},
        ],
    },
    "/groups": {
        "title": "多群物理隔离、文件对账与三阶硬风控",
        "purpose": "管理多群六道防线预设、单群预算硬墙、agent_kb_mount 跨群只读挂载、群文件三态对账及 0-Token 三阶硬风控。",
        "steps": [
            "优先核对群类型预设（INCUBATION/FILE_MANAGER/PUBLIC_OPERATION）与敏感词黑名单；",
            "跨群挂载严禁挂载 PRIVATE_OWNER 轨道，公众群默认开启单群预算墙与防刷屏节流；",
            "文件管理群发现 EXTERNALLY_DELETED 标黄文件后，可一键确认标废历史关联文档；",
            "三阶风控严格禁用无人值守自动踢人，仅支持 DISABLED / SHADOW_AUDIT / SEMI_AUTO_CONFIRM(#Mxx)。",
        ],
        "actions": [
            {"label": "刷新多群状态", "route": "/groups", "kind": "navigate"},
            {"label": "查看工单流水", "route": "/inbox", "kind": "navigate"},
        ],
    },
    "/insights": {
        "title": "每周三层商情洞察与 6 维商业情报",
        "purpose": "查看每周内生复盘、50%/30%/20% 反茧房发现漏斗、6 维 AI 商业案例库、老板汇报生成及自然语言调权提案。",
        "steps": [
            "点击【立即生成本周三层周报】产出群内复盘与三栏外源洞察；",
            "勾选 A/B 级真实商业案例（系统自动拦截 C 级及疑似夸大）一键生成三套老板汇报或 JSON 数据包；",
            "在自然语言调权区可表达兴趣偏好（高危系统权限变更会被 0-Token 拦截）并随时回滚。",
        ],
        "actions": [
            {"label": "前往商情洞察", "route": "/insights", "kind": "navigate"},
            {"label": "去 QQ 空间选材拟稿", "route": "/qzone", "kind": "navigate"},
        ],
    },
    "/memories": {
        "title": "L0/L1 核心记忆、主人私聊性格与双路线语音 ASR",
        "purpose": "管理 L0 800T 底座记忆、/纠偏 提案箱、主人私聊 <=250T 精细性格及双路线 ASR 密级分流开关。",
        "steps": [
            "严格守卫 L0 <= 800 Tokens 与私聊专属性格 <= 250 Tokens，且后者仅对主人私聊生效；",
            "在双路线 ASR 配置区可开启「私密语音优先宿主机本地转写」，并检测宿主机本地端口连通性。",
        ],
        "actions": [
            {"label": "回到驾驶舱日程", "route": "/overview", "kind": "navigate"},
            {"label": "前往收件流解析", "route": "/inbox", "kind": "navigate"},
        ],
    },
}


def sanitize_diagnostic_text(raw: str) -> str:
    """对诊断与回答输出执行密钥/凭证硬脱敏，绝不泄露 .env 秘钥。"""
    cleaned = str(raw or "")
    for pat, repl in _SENSITIVE_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned


def _days_ago_iso(days: int) -> str:
    return (datetime.now(_CST) - timedelta(days=days)).isoformat(timespec="seconds")


def build_page_guide(current_route: str = "/", question: str = "") -> dict[str, Any]:
    """0-Token 生成当前页面定位与实操指导说明。"""
    norm_route = "/" + str(current_route or "/").strip().lstrip("/").split("?")[0].split("#")[0]
    guide = _PAGE_GUIDES.get(norm_route)
    if guide is None:
        prefix = "/" + norm_route.strip("/").split("/")[0] if norm_route != "/" else "/"
        guide = _PAGE_GUIDES.get(prefix, _PAGE_GUIDES["/"])

    q_hint = str(question or "").strip()
    return {
        "route": norm_route,
        "page_title": guide["title"],
        "purpose": guide["purpose"],
        "steps": list(guide["steps"]),
        "actions": list(guide["actions"]),
        "question_context": q_hint[:120] if q_hint else "",
    }


def diagnose_fault(
    core_db: CoreDatabaseManager,
    *,
    public_vec: PublicVectorStore | None = None,
    private_vec: PrivateVectorStore | None = None,
    query: str = "",
    target_id: str | None = None,
    current_route: str = "/",
) -> dict[str, Any]:
    """0-Token 只读故障定位：严格输出 ①位置(表/目录) ②卡点 ③根因 ④修复动作与路由。"""
    q_low = str(query or "").strip().lower()
    tid = str(target_id or "").strip() or None

    with core_db.session() as session:
        # 0) 若指定了 target_id，优先精确追踪该对象所在表与处理状态
        if tid:
            specific = _diagnose_specific_target(
                session, tid, public_vec=public_vec, private_vec=private_vec
            )
            if specific is not None:
                return specific

        # 1) 检查 FinOps 熔断或限额状态
        budget_row = session.execute(
            text("SELECT * FROM finops_daily_budget ORDER BY budget_date_cst DESC LIMIT 1")
        ).mappings().first()
        if budget_row and (
            int(budget_row.get("is_tripped") or 0) == 1
            or any(k in q_low for k in ("预算", "熔断", "429", "budget", "token", "报错", "额度"))
        ):
            tripped = int(budget_row.get("is_tripped") or 0) == 1
            if tripped:
                return _format_fault_report(
                    fault_code="FINOPS_BUDGET_TRIPPED",
                    severity="HIGH",
                    location="core.db -> finops_daily_budget 表 (FinOpsGateway)",
                    blocked_stage="大模型调用网关层 (HIGH_IQ_ON_DEMAND / ECONOMY_FREE 路由被熔断拦截)",
                    root_cause=sanitize_diagnostic_text(
                        str(budget_row.get("tripped_reason") or "当日 Token 或费用预算已触及上限触发自动熔断。")
                    ),
                    fix_actions=[
                        {
                            "label": "前往 FinOps 面板调整日限额或重置开关",
                            "route": "/finops",
                            "kind": "navigate",
                        },
                        {
                            "label": "临时切用 0-Token RRF 精排与断网本地诊断",
                            "route": "/lab",
                            "kind": "navigate",
                        },
                    ],
                    evidence={
                        "budget_date_cst": budget_row.get("budget_date_cst"),
                        "spent_tokens": int(budget_row.get("spent_tokens") or 0),
                        "default_token_limit": int(budget_row.get("default_token_limit") or 0),
                    },
                )

        # 2) 检查附件解析与防爬失败（raw_attachments）
        failed_att = session.execute(
            text(
                "SELECT id, raw_message_id, attachment_type, original_filename, "
                "visibility_scope, parse_status, download_status, parse_error, local_rel_path, created_at "
                "FROM raw_attachments "
                "WHERE parse_status IN ('FAILED', 'ANTI_CRAWL_FAILED') OR download_status = 'FAILED' "
                "ORDER BY created_at DESC LIMIT 1"
            )
        ).mappings().first()
        if failed_att and (
            not q_low
            or any(k in q_low for k in ("附件", "卡片", "截图", "解析", "防爬", "403", "登录墙", "失败", "报错", "诊断"))
        ):
            raw_err = sanitize_diagnostic_text(
                str(failed_att.get("parse_error") or f"download_status={failed_att['download_status']}, parse_status={failed_att['parse_status']}")
            )
            local_dir = str(failed_att.get("local_rel_path") or "data/attachments/")
            return _format_fault_report(
                fault_code="ATTACHMENT_PARSE_OR_ANTICRAWL_FAILED",
                severity="MEDIUM",
                location=f"core.db -> raw_attachments (id={failed_att['id']})；本地目录：{local_dir}",
                blocked_stage=f"多模态采集/解包解析阶段 (parse_status={failed_att['parse_status']}, download_status={failed_att['download_status']})",
                root_cause=raw_err,
                fix_actions=[
                    {
                        "label": "前往收件箱手动补录正文或上传本地截图",
                        "route": "/inbox",
                        "kind": "navigate",
                    },
                    {
                        "label": "在白盒实验室 X 光显微镜核对源码/日志落点",
                        "route": "/lab",
                        "kind": "navigate",
                    },
                ],
                evidence={
                    "attachment_id": failed_att["id"],
                    "raw_message_id": failed_att["raw_message_id"],
                    "attachment_type": failed_att["attachment_type"],
                    "visibility_scope": failed_att["visibility_scope"],
                },
            )

        # 3) 检查异步队列任务失败（async_jobs）
        failed_job = session.execute(
            text(
                "SELECT id, job_type, status, error_message, created_at "
                "FROM async_jobs WHERE status = 'FAILED' ORDER BY created_at DESC LIMIT 1"
            )
        ).mappings().first()
        if failed_job:
            raw_err = sanitize_diagnostic_text(
                str(failed_job.get("error_message") or "异步后台任务执行异常终止")
            )
            route = "/arsenal" if "GITHUB" in str(failed_job.get("job_type") or "").upper() else "/inbox"
            return _format_fault_report(
                fault_code="ASYNC_JOB_FAILED",
                severity="MEDIUM",
                location=f"core.db -> async_jobs (id={failed_job['id']}, job_type={failed_job['job_type']})",
                blocked_stage=f"异步任务调度执行阶段 (status={failed_job['status']})",
                root_cause=raw_err,
                fix_actions=[
                    {"label": "跳转对应工作区重试任务", "route": route, "kind": "navigate"},
                    {"label": "查看运行日志与 FinOps 状态", "route": "/finops", "kind": "navigate"},
                ],
                evidence={"job_id": failed_job["id"], "job_type": failed_job["job_type"]},
            )

        # 4) 检查已发布文档缺失切片或缺失向量（kb_documents / kb_chunks / 物理向量库）
        unindexed_doc = session.execute(
            text(
                "SELECT d.id, d.title, d.visibility_scope, d.pipeline_step, "
                "COUNT(c.id) AS chunk_cnt "
                "FROM kb_documents d "
                "LEFT JOIN kb_chunks c ON c.doc_id = d.id AND c.is_active = 1 "
                "WHERE d.status = 'PUBLISHED' "
                "GROUP BY d.id HAVING chunk_cnt = 0 LIMIT 1"
            )
        ).mappings().first()
        if unindexed_doc:
            scope = str(unindexed_doc["visibility_scope"])
            vec_file = "kb_public_vec.db" if scope == "PUBLIC_GROUP" else "kb_private_vec.db"
            return _format_fault_report(
                fault_code="PUBLISHED_DOC_MISSING_CHUNKS",
                severity="MEDIUM",
                location=f"core.db -> kb_documents(id={unindexed_doc['id']}) / kb_chunks；目标向量库：{vec_file}",
                blocked_stage=f"切片与双轨向量索引阶段 (pipeline_step={unindexed_doc['pipeline_step']}, active_chunks=0)",
                root_cause="已发布文档在 kb_chunks 中无有效激活分片，导致关键词 FTS5 与双轨向量检索均无法召回该文档。",
                fix_actions=[
                    {"label": "前往知识库重新发布或触发重索引", "route": "/kb", "kind": "navigate"},
                    {"label": "在白盒实验室 X 光机查看断点", "route": "/lab", "kind": "navigate"},
                ],
                evidence={
                    "doc_id": unindexed_doc["id"],
                    "title": unindexed_doc["title"],
                    "visibility_scope": scope,
                },
            )

        # 5) 检查原始消息未清洗积压（raw_messages）
        unprocessed_cnt = int(
            session.execute(
                text("SELECT COUNT(*) FROM raw_messages WHERE status = 'UNPROCESSED'")
            ).scalar_one()
        )
        if unprocessed_cnt > 0:
            return _format_fault_report(
                fault_code="RAW_INBOX_BACKLOG",
                severity="LOW",
                location="core.db -> raw_messages 表 (status='UNPROCESSED')",
                blocked_stage="零成本雷达清洗批处理环节 (RadarBatchCleaner 尚未消费待处理队列)",
                root_cause=f"当前共有 {unprocessed_cnt} 条原始消息停留在 UNPROCESSED，尚未生成知识草稿或正式入库。",
                fix_actions=[
                    {"label": "进入收件箱执行批量清洗与入库", "route": "/inbox", "kind": "navigate"},
                ],
                evidence={"unprocessed_count": unprocessed_cnt},
            )

    # 6) 全部健康兜底
    guide = build_page_guide(current_route, question=query)
    return _format_fault_report(
        fault_code="HEALTHY_NO_ACTIVE_FAULT",
        severity="INFO",
        location="core.db（26张表）与 kb_public_vec.db / kb_private_vec.db 全链路",
        blocked_stage="全链路检查通过，当前无卡死或报错阻塞项",
        root_cause="未检测到 FinOps 熔断、防爬附件报错、失败异步任务或漏建索引的已发布文档。",
        fix_actions=guide["actions"],
        evidence={"checked_at": now_cst_iso(), "route": guide["route"]},
    )


def _diagnose_specific_target(
    session: Any,
    target_id: str,
    *,
    public_vec: PublicVectorStore | None,
    private_vec: PrivateVectorStore | None,
) -> dict[str, Any] | None:
    doc = session.execute(
        text("SELECT * FROM kb_documents WHERE id = :id"), {"id": target_id}
    ).mappings().first()
    if doc:
        did = str(doc["id"])
        scope = str(doc["visibility_scope"])
        chunk_rows = session.execute(
            text("SELECT id FROM kb_chunks WHERE doc_id = :id AND is_active = 1"),
            {"id": did},
        ).fetchall()
        chunk_ids = [int(r[0]) for r in chunk_rows]
        fts_cnt = int(
            session.execute(
                text("SELECT COUNT(*) FROM kb_chunks_fts WHERE doc_id = :id"),
                {"id": did},
            ).scalar_one()
        )
        vec_file = "kb_public_vec.db" if scope == "PUBLIC_GROUP" else "kb_private_vec.db"
        vec_cnt = 0
        if chunk_ids and (public_vec or private_vec):
            reg = session.execute(
                text(
                    "SELECT table_name FROM vector_index_registry "
                    "WHERE visibility_scope = :sc AND status = 'ACTIVE' LIMIT 1"
                ),
                {"sc": scope},
            ).mappings().first()
            store = public_vec if scope == "PUBLIC_GROUP" else private_vec
            if reg and store and store.table_exists(str(reg["table_name"])):
                vec_cnt = len(store.fetch_vectors_by_chunk_ids(str(reg["table_name"]), chunk_ids))

        if doc["status"] == "DRAFT":
            return _format_fault_report(
                fault_code="DOC_STUCK_IN_DRAFT",
                severity="LOW",
                location=f"core.db -> kb_documents(id={did})；所属轨道：{scope}",
                blocked_stage=f"草稿待审核/待发布阶段 (status=DRAFT, pipeline_step={doc['pipeline_step']})",
                root_cause="文档当前处于草稿态，尚未发布到 v_public_published_docs 公开视图或正式向量表。",
                fix_actions=[
                    {"label": "在编辑器中审核并发布该文档", "route": "/editor", "kind": "navigate"},
                    {"label": "在 X 光显微镜查看当前状态", "route": "/lab", "kind": "navigate"},
                ],
                evidence={"doc_id": did, "chunks": len(chunk_ids), "fts": fts_cnt, "vec": vec_cnt},
            )
        if not chunk_ids or fts_cnt == 0 or ((public_vec or private_vec) and vec_cnt == 0):
            return _format_fault_report(
                fault_code="DOC_INDEX_INCOMPLETE",
                severity="MEDIUM",
                location=f"core.db -> kb_chunks / kb_chunks_fts；向量库：{vec_file}",
                blocked_stage="切片与向量同步阶段（索引不完整）",
                root_cause=f"文档 {did} 索引计数异常：chunks={len(chunk_ids)}, fts={fts_cnt}, vec={vec_cnt}。",
                fix_actions=[
                    {"label": "在知识库触发重建索引", "route": "/kb", "kind": "navigate"},
                    {"label": "进入白盒实验室对比召回表现", "route": "/lab", "kind": "navigate"},
                ],
                evidence={"doc_id": did, "chunks": len(chunk_ids), "fts": fts_cnt, "vec": vec_cnt},
            )
        return _format_fault_report(
            fault_code="DOC_HEALTHY",
            severity="INFO",
            location=f"core.db -> kb_documents(id={did}) + {vec_file}",
            blocked_stage="全链路已完成索引与隔离入库",
            root_cause=f"文档《{doc['title']}》状态 {doc['status']}，已切分 {len(chunk_ids)} 个分片，FTS={fts_cnt}，向量={vec_cnt}。",
            fix_actions=[{"label": "前往白盒实验室调参测试", "route": "/lab", "kind": "navigate"}],
            evidence={"doc_id": did, "chunks": len(chunk_ids), "fts": fts_cnt, "vec": vec_cnt},
        )

    att = session.execute(
        text("SELECT * FROM raw_attachments WHERE id = :id"), {"id": target_id}
    ).mappings().first()
    if att:
        err = sanitize_diagnostic_text(str(att.get("parse_error") or "无报错详情"))
        return _format_fault_report(
            fault_code="ATTACHMENT_TRACE",
            severity="MEDIUM" if "FAILED" in str(att["parse_status"]) else "INFO",
            location=f"core.db -> raw_attachments(id={att['id']})；本地目录：{att.get('local_rel_path') or '-'}",
            blocked_stage=f"附件下载/解析节点 (download={att['download_status']}, parse={att['parse_status']})",
            root_cause=err,
            fix_actions=[{"label": "去收件箱处理该附件", "route": "/inbox", "kind": "navigate"}],
            evidence={"attachment_id": att["id"], "parse_status": att["parse_status"]},
        )
    return None


def _format_fault_report(
    *,
    fault_code: str,
    severity: str,
    location: str,
    blocked_stage: str,
    root_cause: str,
    fix_actions: list[dict[str, str]],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    action_text = "；".join(f"{a['label']}({a['route']})" for a in fix_actions) or "无需额外操作"
    markdown = "\n".join(
        [
            f"1. **数据具体位置（表/目录）**：{location}",
            f"2. **卡住的处理环节**：{blocked_stage}",
            f"3. **真实报错根因**：{root_cause}",
            f"4. **一键修复操作与跳转路由**：{action_text}",
        ]
    )
    return {
        "fault_code": fault_code,
        "severity": severity,
        "read_only": True,
        "zero_token": True,
        "sections": {
            "location": location,
            "blocked_stage": blocked_stage,
            "root_cause": root_cause,
            "fix_actions": fix_actions,
        },
        "fix_actions": fix_actions,
        "evidence": evidence,
        "markdown_zh": markdown,
    }


def audit_data_governance(
    core_db: CoreDatabaseManager,
    *,
    stale_days: int = 7,
) -> dict[str, Any]:
    """0-Token 全站数据治理只读盘点（只统计与提示，绝不越权删改任何数据）。"""
    cutoff_iso = _days_ago_iso(max(1, int(stale_days)))
    with core_db.session() as session:
        unprocessed_msgs = int(
            session.execute(
                text("SELECT COUNT(*) FROM raw_messages WHERE status = 'UNPROCESSED'")
            ).scalar_one()
        )
        total_drafts = int(
            session.execute(
                text("SELECT COUNT(*) FROM kb_documents WHERE status = 'DRAFT'")
            ).scalar_one()
        )
        stale_drafts = session.execute(
            text(
                "SELECT id, title, visibility_scope, updated_at FROM kb_documents "
                "WHERE status = 'DRAFT' AND updated_at <= :cutoff ORDER BY updated_at ASC LIMIT 20"
            ),
            {"cutoff": cutoff_iso},
        ).mappings().all()
        failed_atts = session.execute(
            text(
                "SELECT id, attachment_type, original_filename, parse_status, parse_error "
                "FROM raw_attachments WHERE parse_status IN ('FAILED', 'ANTI_CRAWL_FAILED') "
                "ORDER BY created_at DESC LIMIT 20"
            )
        ).mappings().all()
        failed_jobs = session.execute(
            text(
                "SELECT id, job_type, error_message "
                "FROM async_jobs WHERE status = 'FAILED' ORDER BY created_at DESC LIMIT 20"
            )
        ).mappings().all()
        dup_titles = session.execute(
            text(
                "SELECT lower(trim(title)) AS norm_title, COUNT(*) AS cnt "
                "FROM kb_documents WHERE status != 'RECYCLE_BIN' AND trim(title) != '' "
                "GROUP BY norm_title HAVING cnt > 1 ORDER BY cnt DESC LIMIT 15"
            )
        ).mappings().all()
        unindexed_published = int(
            session.execute(
                text(
                    "SELECT COUNT(*) FROM ("
                    "SELECT d.id FROM kb_documents d "
                    "LEFT JOIN kb_chunks c ON c.doc_id = d.id AND c.is_active = 1 "
                    "WHERE d.status = 'PUBLISHED' GROUP BY d.id HAVING COUNT(c.id) = 0)"
                )
            ).scalar_one()
        )

    items = [
        {
            "key": "unprocessed_inbox",
            "title": "未清洗原始消息积压",
            "count": unprocessed_msgs,
            "route": "/inbox",
            "suggestion_zh": "前往收件箱执行 RadarBatchCleaner 批量清洗入库。" if unprocessed_msgs else "收件箱已清空。",
        },
        {
            "key": "stale_drafts",
            "title": f"滞留超过 {stale_days} 天的草稿文档（总草稿 {total_drafts} 篇）",
            "count": len(stale_drafts),
            "samples": [dict(r) for r in stale_drafts[:5]],
            "route": "/kb",
            "suggestion_zh": "审核后发布入库，或移入回收站减少库内噪音。" if stale_drafts else "暂无长期滞留草稿。",
        },
        {
            "key": "failed_attachments",
            "title": "防爬拦截/解析失败附件",
            "count": len(failed_atts),
            "samples": [
                {
                    "id": r["id"],
                    "attachment_type": r["attachment_type"],
                    "parse_status": r["parse_status"],
                    "parse_error": sanitize_diagnostic_text(str(r.get("parse_error") or "")),
                }
                for r in failed_atts[:5]
            ],
            "route": "/inbox",
            "suggestion_zh": "在收件箱手动补录正文或上传本地截图完成解析。" if failed_atts else "附件解析状态正常。",
        },
        {
            "key": "failed_async_jobs",
            "title": "失败异步后台任务",
            "count": len(failed_jobs),
            "samples": [
                {
                    "id": r["id"],
                    "job_type": r["job_type"],
                    "error_message": sanitize_diagnostic_text(str(r.get("error_message") or "")),
                }
                for r in failed_jobs[:5]
            ],
            "route": "/arsenal",
            "suggestion_zh": "检查失败任务目标条目并按需重试。" if failed_jobs else "后台任务队列健康。",
        },
        {
            "key": "duplicate_titles",
            "title": "疑似重复标题文档组",
            "count": len(dup_titles),
            "samples": [dict(r) for r in dup_titles[:5]],
            "route": "/kb",
            "suggestion_zh": "建议由主人核对内容后合并同类条目或将冗余版本置为废弃。" if dup_titles else "未发现明显重复标题。",
        },
        {
            "key": "unindexed_published",
            "title": "已发布但缺失激活分片/向量的文档",
            "count": unindexed_published,
            "route": "/kb",
            "suggestion_zh": "在知识库触发一次重索引或发布校验。" if unindexed_published else "所有已发布文档索引完整。",
        },
    ]

    total_issues = sum(int(item["count"]) for item in items)
    return {
        "read_only": True,
        "zero_token": True,
        "checked_at": now_cst_iso(),
        "total_attention_items": total_issues,
        "items": items,
        "summary_zh": (
            f"只读治理盘点完成：共发现 {total_issues} 项待关注条目"
            f"（未清洗消息 {unprocessed_msgs}、滞留草稿 {len(stale_drafts)}、失败附件 {len(failed_atts)}、"
            f"失败任务 {len(failed_jobs)}、重复标题组 {len(dup_titles)}、漏索引文档 {unindexed_published}）。"
        ),
    }


def run_offline_diagnose(
    core_db: CoreDatabaseManager,
    *,
    public_vec: PublicVectorStore | None = None,
    private_vec: PrivateVectorStore | None = None,
    question: str = "",
    target_id: str | None = None,
    current_route: str = "/",
    fallback_reason: str | None = None,
) -> dict[str, Any]:
    """0-Token 断网/熔断兜底诊断总装：合并四段式定位 + 治理盘点 + 页面引导。"""
    fault = diagnose_fault(
        core_db,
        public_vec=public_vec,
        private_vec=private_vec,
        query=question,
        target_id=target_id,
        current_route=current_route,
    )
    governance = audit_data_governance(core_db)
    guide = build_page_guide(current_route, question=question)

    banner = (
        f"【0-Token 本地只读诊断兜底已激活（原因：{sanitize_diagnostic_text(fallback_reason)}）】"
        if fallback_reason
        else "【0-Token 本地只读诊断结果】"
    )
    answer = "\n\n".join(
        [
            banner,
            fault["markdown_zh"],
            f"【全局数据治理只读速览】\n{governance['summary_zh']}",
            f"【当前页面导航（{guide['page_title']} {guide['route']}）】\n"
            + "\n".join(f"- {s}" for s in guide["steps"]),
        ]
    )
    return {
        "answer": sanitize_diagnostic_text(answer),
        "degraded": bool(fallback_reason),
        "zero_token_offline": True,
        "read_only": True,
        "fault_report": fault,
        "governance": governance,
        "page_guide": guide,
        "fix_actions": fault["fix_actions"],
    }
