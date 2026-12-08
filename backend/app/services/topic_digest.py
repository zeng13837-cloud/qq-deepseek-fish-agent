"""Phase 6 专题滚动摘要生成与双轨物理隔离发布服务（doc_kind='TOPIC_DIGEST'）。"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import text

from app.db.core import CoreDatabaseManager
from app.db.vectors import VisibilityScope
from app.gateway.finops_breaker import FinOpsGateway
from app.memory.isolation import KnowledgeIsolationService


class TopicDigestService:
    """按 (topic_name, visibility_scope) 严格隔离生成并滚动发布 TOPIC_DIGEST 宏观摘要。"""

    def __init__(
        self,
        core_db: CoreDatabaseManager,
        isolation: KnowledgeIsolationService,
        finops_gateway: FinOpsGateway,
    ) -> None:
        self.core_db = core_db
        self.isolation = isolation
        self.finops = finops_gateway
        self._topic_locks: dict[tuple[str, str], asyncio.Lock] = {}

    def _lock_for(self, scope: str, topic: str) -> asyncio.Lock:
        key = (scope, topic)
        lock = self._topic_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._topic_locks[key] = lock
        return lock

    def list_topics(
        self, visibility_scope: VisibilityScope | None = None
    ) -> list[dict[str, Any]]:
        """汇总双轨现有已发布专题统计与对应 TOPIC_DIGEST 摘要文档快照。"""
        scopes: list[VisibilityScope] = (
            [visibility_scope] if visibility_scope else ["PUBLIC_GROUP", "PRIVATE_OWNER"]
        )
        results: list[dict[str, Any]] = []

        with self.core_db.session() as session:
            for sc in scopes:
                if sc == "PUBLIC_GROUP":
                    # 公开轨严格只读 v_public_published_docs
                    source_rows = session.execute(
                        text(
                            "SELECT topic_name, COUNT(*) AS doc_count, MAX(updated_at) AS last_doc_at "
                            "FROM v_public_published_docs "
                            "WHERE doc_kind != 'TOPIC_DIGEST' AND TRIM(topic_name) != '' "
                            "GROUP BY topic_name ORDER BY last_doc_at DESC"
                        )
                    ).mappings().all()
                    digest_rows = session.execute(
                        text(
                            "SELECT id, topic_name, title, updated_at FROM v_public_published_docs "
                            "WHERE doc_kind = 'TOPIC_DIGEST'"
                        )
                    ).mappings().all()
                else:
                    source_rows = session.execute(
                        text(
                            "SELECT topic_name, COUNT(*) AS doc_count, MAX(updated_at) AS last_doc_at "
                            "FROM kb_documents "
                            "WHERE visibility_scope = 'PRIVATE_OWNER' AND status = 'PUBLISHED' "
                            "AND doc_kind != 'TOPIC_DIGEST' AND TRIM(topic_name) != '' "
                            "GROUP BY topic_name ORDER BY last_doc_at DESC"
                        )
                    ).mappings().all()
                    digest_rows = session.execute(
                        text(
                            "SELECT id, topic_name, title, updated_at FROM kb_documents "
                            "WHERE visibility_scope = 'PRIVATE_OWNER' AND status = 'PUBLISHED' "
                            "AND doc_kind = 'TOPIC_DIGEST'"
                        )
                    ).mappings().all()

                digest_map = {str(d["topic_name"]): dict(d) for d in digest_rows}
                for s in source_rows:
                    tname = str(s["topic_name"])
                    dig = digest_map.get(tname)
                    results.append(
                        {
                            "topic_name": tname,
                            "visibility_scope": sc,
                            "source_doc_count": int(s["doc_count"]),
                            "last_doc_updated_at": s["last_doc_at"],
                            "digest_doc_id": str(dig["id"]) if dig else None,
                            "digest_title": str(dig["title"]) if dig else None,
                            "digest_updated_at": str(dig["updated_at"]) if dig else None,
                        }
                    )
        return results

    async def rebuild_digest(
        self,
        *,
        topic_name: str,
        visibility_scope: VisibilityScope = "PUBLIC_GROUP",
    ) -> dict[str, Any]:
        """为指定 (topic_name, visibility_scope) 合成专题滚动摘要并发布入库。"""
        topic = topic_name.strip()
        if not topic:
            raise ValueError("专题名称 topic_name 不能为空")

        async with self._lock_for(visibility_scope, topic):
            with self.core_db.session() as session:
                if visibility_scope == "PUBLIC_GROUP":
                    # 代码铁律 #1：公开专题摘要严格经 v_public_published_docs 读取，绝不触碰 PRIVATE_OWNER / PRIVATE_NOTE
                    source_docs = session.execute(
                        text(
                            "SELECT id, title, content_md, updated_at FROM v_public_published_docs "
                            "WHERE topic_name = :topic AND doc_kind != 'TOPIC_DIGEST' "
                            "ORDER BY updated_at ASC"
                        ),
                        {"topic": topic},
                    ).mappings().all()
                else:
                    source_docs = session.execute(
                        text(
                            "SELECT id, title, content_md, updated_at FROM kb_documents "
                            "WHERE visibility_scope = 'PRIVATE_OWNER' AND status = 'PUBLISHED' "
                            "AND doc_kind != 'TOPIC_DIGEST' AND topic_name = :topic "
                            "ORDER BY updated_at ASC"
                        ),
                        {"topic": topic},
                    ).mappings().all()

                existing_digest = session.execute(
                    text(
                        "SELECT id, updated_at FROM kb_documents "
                        "WHERE doc_kind = 'TOPIC_DIGEST' AND visibility_scope = :sc "
                        "AND topic_name = :topic AND status != 'RECYCLE_BIN' "
                        "ORDER BY updated_at DESC LIMIT 1"
                    ),
                    {"sc": visibility_scope, "topic": topic},
                ).mappings().first()

            if not source_docs:
                raise ValueError(
                    f"作用域 {visibility_scope} 下专题「{topic}」暂无已发布的明细文档，无法生成滚动摘要"
                )

            digest_body = await self._synthesize_rolling_digest(
                topic=topic,
                visibility_scope=visibility_scope,
                source_docs=[dict(d) for d in source_docs],
            )
            title_prefix = "【公开专题摘要】" if visibility_scope == "PUBLIC_GROUP" else "【私密专题摘要】"
            digest_title = f"{title_prefix}{topic} 滚动演进综述"
            existing_id = str(existing_digest["id"]) if existing_digest else None
            expected_ts = str(existing_digest["updated_at"]) if existing_digest else None

            saved = self.isolation.save_dual_track(
                existing_id,
                title=digest_title,
                public_content_md=digest_body,
                private_note_md="",
                visibility_scope=visibility_scope,
                doc_kind="TOPIC_DIGEST",
                topic_name=topic,
                tags=["TOPIC_DIGEST", topic],
                maturity_status="ADOPTED",
                expected_updated_at=expected_ts,
            )
            published = await self.isolation.publish_document(
                saved["id"],
                change_summary=f"Phase 6 滚动合成专题摘要（{len(source_docs)} 篇源文档）",
            )
            with self.core_db.session() as session:
                doc_row = session.execute(
                    text("SELECT * FROM kb_documents WHERE id = :id"), {"id": saved["id"]}
                ).mappings().one()
            return {
                "topic_name": topic,
                "visibility_scope": visibility_scope,
                "source_doc_count": len(source_docs),
                "digest_doc": dict(doc_row),
                "publish_result": published,
            }

    async def _synthesize_rolling_digest(
        self,
        *,
        topic: str,
        visibility_scope: VisibilityScope,
        source_docs: list[dict[str, Any]],
    ) -> str:
        sections: list[str] = []
        for idx, doc in enumerate(source_docs, start=1):
            snippet = str(doc["content_md"] or "").strip()[:1200]
            sections.append(f"[{idx}]《{doc['title']}》（{doc['updated_at']}）\n{snippet}")

        scope_desc = (
            "公开群协作知识库（仅限 PUBLIC_GROUP，严禁推断未提供的私密细节）"
            if visibility_scope == "PUBLIC_GROUP"
            else "主人高密级双域知识库（含私密批注与内部记录）"
        )
        batch_text = "\n\n---\n\n".join(sections)[:9000]
        resp = await self.finops.call_chat(
            tier="ECONOMY_FREE",
            module_name="QA_CREATION",
            messages=[
                {
                    "role": "system",
                    "content": (
                        f"你是严谨的知识归纳编辑。请基于给定的{scope_desc}文档，"
                        "撰写结构化专题滚动摘要（Markdown），包含："
                        "1) 专题核心结论；2) 关键方案演进脉络；3) 依据出处清单。"
                        "严禁编造输入文档未提及的数字、人名或承诺。"
                    ),
                },
                {
                    "role": "user",
                    "content": f"专题：{topic}\n待归纳源文档（共 {len(source_docs)} 篇）：\n\n{batch_text}",
                },
            ],
        )
        data = resp.get("data") or {}
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            text_out = str((choices[0].get("message") or {}).get("content", "")).strip()
            if text_out:
                return text_out
        return f"# {topic} 专题滚动摘要\n\n" + "\n".join(
            f"- **{d['title']}**（{d['updated_at']}）：{str(d['content_md'])[:160]}"
            for d in source_docs
        )
