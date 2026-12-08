"""大肥鱼智能体系统 FastAPI 入口、服务装配与定时调度生命周期管理。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.adapters.asr import PluggableAsrRouter
from app.adapters.exporters import (
    ExportRegistry,
    FeishuWikiAdapter,
    FeishuWikiSyncService,
    LocalMarkdownAdapter,
)
from app.adapters.onebot_v11 import OneBotV11Adapter
from app.api.advisor_board import advisor_board_router
from app.api.evals import evals_router
from app.api.evolution import evolution_router
from app.api.exports import exports_router
from app.api.finops import finops_router
from app.api.floating_agent import floating_agent_router
from app.api.github_arsenal import arsenal_router
from app.api.ingest import ingest_router, ws_router
from app.api.insights import insights_router
from app.api.kb import kb_router
from app.api.lab_v2 import lab_v2_router
from app.api.memories import memories_router
from app.api.moderation import moderation_router
from app.api.multi_group import multi_group_router
from app.api.ops import ops_router
from app.api.persona import persona_router
from app.api.pipeline import pipeline_router
from app.api.qzone import qzone_router
from app.api.routes import router as api_router
from app.config import Settings, get_settings
from app.db.init_db import bootstrap_databases
from app.gateway.command_parser import BudgetCommandDispatcher, CommandParser
from app.gateway.error_translator import register_global_exception_handlers
from app.gateway.finops_breaker import FinOpsGateway
from app.memory.core_memory import CoreMemoryService
from app.memory.entity_graph import EntityGraphService
from app.memory.injector import LayeredPromptInjector, ShortTermWindowStore
from app.memory.isolation import KnowledgeIsolationService
from app.memory.proposals import MemoryProposalService
from app.pipeline.chunker import TeachingChunker
from app.pipeline.cleaner import RadarBatchCleaner
from app.pipeline.embedder import DualTrackEmbedder, VectorRegistryManager
from app.pipeline.parser import MultimodalParser
from app.pipeline.platform_extractors import register_builtin_platform_extractors
from app.pipeline.public_retriever import PublicRetriever
from app.pipeline.registry import PipelineRegistry
from app.pipeline.reranker import RemoteApiReranker, RrfMetadataReranker
from app.pipeline.retriever import NoOpReranker, PrivateDebugRetriever
from app.services.account_shield import AccountShieldService, is_risk_disconnect_reason
from app.services.arsenal import ArsenalService
from app.services.backup_alert import BackupAndAlertService
from app.services.chat_orchestrator import ChatOrchestrator
from app.services.floating_agent import FloatingAgentService
from app.services.golden_eval import GoldenEvalService
from app.services.group_file_sync import GroupFileSyncService
from app.services.group_manager import GroupManagerService
from app.services.inbox import InboxService
from app.services.ingest import IngestService
from app.services.ingest_rules import IngestRulesService
from app.services.inspiration_board import InspirationBoardService
from app.services.moderation_guard import ModerationGuard
from app.services.multi_group import MultiGroupService
from app.services.owner_scheduler import OwnerSchedulerService
from app.services.preflight import PreflightService
from app.services.private_persona import PrivatePersonaService
from app.services.qzone_publisher import QZoneService
from app.services.scheduler_jobs import SchedulerJobsService
from app.services.shadow_reindex import ShadowReindexService
from app.services.tech_advisor import TechAdvisorService
from app.services.topic_digest import TopicDigestService
from app.services.weekly_insight import WeeklyInsightService
from app.services.whitebox_lab import WhiteboxLabService

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    utc_clock: Callable[[], datetime] | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    """构建配置隔离的 FastAPI 应用实例（便于生产启动与单元测试沙箱注入）。"""
    active_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        core_db, public_vec, private_vec, summary = bootstrap_databases(active_settings)

        onebot = OneBotV11Adapter(
            ws_token=active_settings.onebot_ws_token,
            rate_limit_min_interval_ms=active_settings.onebot_rate_limit_min_interval_ms,
        )
        ingest_service = IngestService(
            core_db=core_db,
            settings=active_settings,
            onebot=onebot,
            http_client_factory=http_client_factory,
        )
        backup_alert = BackupAndAlertService(
            core_db=core_db,
            settings=active_settings,
            onebot=onebot,
        )
        command_parser = CommandParser()
        budget_dispatcher = BudgetCommandDispatcher(
            core_db=core_db,
            settings=active_settings,
            parser=command_parser,
            onebot=onebot,
            utc_clock=utc_clock,
        )
        finops_gateway = FinOpsGateway(
            core_db=core_db,
            settings=active_settings,
            http_client_factory=http_client_factory,
            clock=utc_clock,
        )
        inbox_service = InboxService(core_db=core_db, settings=active_settings)
        vec_registry_mgr = VectorRegistryManager(
            core_db=core_db, public_vec=public_vec, private_vec=private_vec
        )
        pipeline_registry = PipelineRegistry()
        register_builtin_platform_extractors(pipeline_registry)
        asr_router = PluggableAsrRouter(
            core_db=core_db,
            settings=active_settings,
            finops=finops_gateway,
            http_client_factory=http_client_factory,
        )
        parser_impl = MultimodalParser(
            core_db=core_db,
            settings=active_settings,
            finops=finops_gateway,
            onebot=onebot,
            http_client_factory=http_client_factory,
            registry=pipeline_registry,
            asr_router=asr_router,
        )
        cleaner_impl = RadarBatchCleaner(core_db=core_db, finops=finops_gateway)
        chunker_impl = TeachingChunker(estimator=finops_gateway.estimator)
        embedder_impl = DualTrackEmbedder(
            core_db=core_db,
            public_vec=public_vec,
            private_vec=private_vec,
            finops=finops_gateway,
            registry_manager=vec_registry_mgr,
        )
        reranker_impl = NoOpReranker()
        rrf_reranker_impl = RrfMetadataReranker()
        remote_reranker_impl = RemoteApiReranker(
            finops=finops_gateway,
            fallback_rrf=rrf_reranker_impl,
        )
        reranker_map = {
            "noop": reranker_impl,
            "rrf": rrf_reranker_impl,
            "remote": remote_reranker_impl,
        }
        entity_graph_service = EntityGraphService(core_db=core_db)
        # 代码铁律 #1：群聊公开检索器严禁注入 private_vec
        public_retriever_impl = PublicRetriever(
            core_db=core_db,
            public_vec=public_vec,
            embedder=embedder_impl,
            reranker=reranker_impl,
            reranker_map=reranker_map,
            entity_graph=entity_graph_service,
        )
        debug_retriever_impl = PrivateDebugRetriever(
            core_db=core_db,
            public_vec=public_vec,
            private_vec=private_vec,
            embedder=embedder_impl,
            reranker=reranker_impl,
            reranker_map=reranker_map,
            entity_graph=entity_graph_service,
        )

        pipeline_registry.register_parser("default", parser_impl, as_default=True)
        pipeline_registry.register_cleaner("default", cleaner_impl, as_default=True)
        pipeline_registry.register_chunker("default", chunker_impl, as_default=True)
        pipeline_registry.register_embedder("default", embedder_impl, as_default=True)
        pipeline_registry.register_reranker("noop", reranker_impl, as_default=True)
        pipeline_registry.register_reranker("rrf", rrf_reranker_impl)
        pipeline_registry.register_reranker("remote", remote_reranker_impl)
        pipeline_registry.register_public_retriever("public", public_retriever_impl, as_default=True)
        pipeline_registry.register_debug_retriever("debug", debug_retriever_impl, as_default=True)

        feishu_sync_service = FeishuWikiSyncService(
            core_db=core_db,
            settings=active_settings,
            http_client_factory=http_client_factory,
            retry_delays=(0.05, 0.1, 0.2) if http_client_factory is not None else (2.0, 8.0, 20.0),
            min_request_interval_sec=0.0 if http_client_factory is not None else 0.08,
        )
        export_registry = ExportRegistry()
        export_registry.register(LocalMarkdownAdapter(core_db=core_db, settings=active_settings))
        export_registry.register(FeishuWikiAdapter(feishu_sync_service))

        isolation_service = KnowledgeIsolationService(
            core_db=core_db,
            public_vec=public_vec,
            private_vec=private_vec,
            settings=active_settings,
            chunker=chunker_impl,
            embedder=embedder_impl,
            export_registry=export_registry,
            registry_manager=vec_registry_mgr,
            entity_graph=entity_graph_service,
        )
        arsenal_service = ArsenalService(
            core_db=core_db,
            isolation=isolation_service,
            finops=finops_gateway,
        )
        ingest_rules_service = IngestRulesService(
            core_db=core_db,
            finops=finops_gateway,
        )

        core_memory_service = CoreMemoryService(
            core_db=core_db,
            estimator=finops_gateway.estimator,
        )
        short_term_store = ShortTermWindowStore(
            core_db=core_db,
            estimator=finops_gateway.estimator,
        )
        ingest_service.on_group_recall = short_term_store.mark_recalled
        layered_injector = LayeredPromptInjector(
            settings=active_settings,
            core_memory=core_memory_service,
            public_retriever=public_retriever_impl,
            private_retriever=debug_retriever_impl,
            window_store=short_term_store,
            estimator=finops_gateway.estimator,
        )
        account_shield = AccountShieldService(core_db=core_db)
        multi_group_service = MultiGroupService(
            core_db=core_db,
            settings=active_settings,
            onebot=onebot,
            account_shield=account_shield,
        )
        multi_group_service.ensure_configured_groups()
        group_file_sync_service = GroupFileSyncService(
            core_db=core_db,
            settings=active_settings,
            onebot=onebot,
            isolation=isolation_service,
        )
        group_manager_service = GroupManagerService(
            core_db=core_db,
            settings=active_settings,
            onebot_adapter=onebot,
            finops_gateway=finops_gateway,
            account_shield=account_shield,
        )
        moderation_guard = ModerationGuard(
            core_db=core_db,
            settings=active_settings,
            onebot_adapter=onebot,
            account_shield=account_shield,
        )
        memory_proposals_service = MemoryProposalService(
            core_db=core_db,
            core_memory=core_memory_service,
        )
        topic_digest_service = TopicDigestService(
            core_db=core_db,
            isolation=isolation_service,
            finops_gateway=finops_gateway,
        )
        shadow_reindex_service = ShadowReindexService(
            core_db=core_db,
            registry_manager=vec_registry_mgr,
            finops_gateway=finops_gateway,
        )
        scheduler_jobs_service = SchedulerJobsService(
            core_db=core_db,
            settings=active_settings,
            cleaner=cleaner_impl,
            group_manager=group_manager_service,
            finops_gateway=finops_gateway,
            onebot_adapter=onebot,
            backup_alert=backup_alert,
        )
        scheduler_jobs_service.recover_stale_jobs(stale_minutes=0)
        vec_registry_mgr.recover_stale_building_registries()
        feishu_sync_service.bind_loop(asyncio.get_running_loop())

        tech_advisor_service = TechAdvisorService(
            core_db=core_db,
            settings=active_settings,
            finops_gateway=finops_gateway,
            window_store=short_term_store,
            onebot_adapter=onebot,
        )
        inspiration_board_service = InspirationBoardService(
            core_db=core_db,
            settings=active_settings,
            private_retriever=debug_retriever_impl,
            finops_gateway=finops_gateway,
            ingest_service=ingest_service,
        )
        qzone_service = QZoneService(
            core_db=core_db,
            settings=active_settings,
            core_memory=core_memory_service,
            finops_gateway=finops_gateway,
            onebot=onebot,
            http_client_factory=http_client_factory,
            clock=utc_clock,
            account_shield=account_shield,
            backup_alert=backup_alert,
        )
        weekly_insight_service = WeeklyInsightService(
            core_db=core_db,
            settings=active_settings,
            isolation=isolation_service,
            finops_gateway=finops_gateway,
            onebot_adapter=onebot,
            account_shield=account_shield,
        )
        private_persona_service = PrivatePersonaService(
            core_db=core_db,
            estimator=finops_gateway.estimator,
        )
        owner_scheduler_service = OwnerSchedulerService(
            core_db=core_db,
            settings=active_settings,
            private_persona=private_persona_service,
            account_shield=account_shield,
            onebot_adapter=onebot,
            finops_gateway=finops_gateway,
            clock=utc_clock,
        )
        scheduler_jobs_service.weekly_insight = weekly_insight_service
        scheduler_jobs_service.owner_scheduler = owner_scheduler_service

        chat_orchestrator = ChatOrchestrator(
            settings=active_settings,
            core_db=core_db,
            core_memory=core_memory_service,
            injector=layered_injector,
            public_retriever=public_retriever_impl,
            private_retriever=debug_retriever_impl,
            finops_gateway=finops_gateway,
            group_manager=group_manager_service,
            moderation_guard=moderation_guard,
            onebot_adapter=onebot,
            memory_proposals=memory_proposals_service,
            tech_advisor=tech_advisor_service,
            ingest_service=ingest_service,
            qzone_service=qzone_service,
            account_shield=account_shield,
            arsenal_service=arsenal_service,
            multi_group=multi_group_service,
            weekly_insight=weekly_insight_service,
            owner_scheduler=owner_scheduler_service,
        )

        async def _on_onebot_event(event: dict[str, Any]) -> dict[str, Any]:
            # 先无条件执行 0-Token 录制，再由 0-Token 本地正则引擎拦截处理 /预算 解锁指令，最后由 Phase 5 调度器按需回复或建单
            ingest_res = await ingest_service.handle_onebot_event(event)
            if await budget_dispatcher.dispatch_if_budget_command(event):
                return ingest_res
            await chat_orchestrator.handle_event(event, ingest_res=ingest_res)
            return ingest_res

        async def _on_onebot_connected() -> None:
            await ingest_service.run_backfill()

        async def _on_onebot_disconnected(reason: str) -> None:
            if is_risk_disconnect_reason(reason):
                account_shield.trigger_disconnect_protection(reason)
            await backup_alert.send_disconnect_alert(reason)

        onebot.on_event = _on_onebot_event
        onebot.on_connected = _on_onebot_connected
        onebot.on_disconnected = _on_onebot_disconnected

        scheduler: AsyncIOScheduler | None = None
        if active_settings.enable_scheduler:
            await owner_scheduler_service.evaluate_due_schedules()
            scheduler = AsyncIOScheduler(timezone=active_settings.tz)
            scheduler.add_job(
                backup_alert.run_online_backup,
                "cron",
                hour=3,
                minute=30,
                id="daily_online_backup",
                replace_existing=True,
            )

            async def _heartbeat_watchdog() -> None:
                if onebot.is_heartbeat_stale(active_settings.onebot_heartbeat_timeout_sec):
                    await backup_alert.send_disconnect_alert(
                        f"OneBot 心跳静默超过 {active_settings.onebot_heartbeat_timeout_sec}s"
                    )

            scheduler.add_job(
                _heartbeat_watchdog,
                "interval",
                seconds=60,
                id="onebot_heartbeat_watchdog",
                replace_existing=True,
            )
            scheduler_jobs_service.sync_apscheduler_jobs(scheduler)
            scheduler.start()

        app_instance.state.settings = active_settings
        app_instance.state.core_db = core_db
        app_instance.state.public_vec = public_vec
        app_instance.state.private_vec = private_vec
        app_instance.state.db_summary = summary
        app_instance.state.onebot = onebot
        app_instance.state.ingest = ingest_service
        app_instance.state.backup_alert = backup_alert
        app_instance.state.command_parser = command_parser
        app_instance.state.budget_dispatcher = budget_dispatcher
        app_instance.state.finops = finops_gateway
        app_instance.state.inbox = inbox_service
        golden_eval_service = GoldenEvalService(
            core_db=core_db,
            settings=active_settings,
            pipeline_registry=pipeline_registry,
            clock=utc_clock,
        )
        preflight_service = PreflightService(
            core_db=core_db,
            public_vec=public_vec,
            private_vec=private_vec,
            settings=active_settings,
            onebot=onebot,
            ingest=ingest_service,
            finops=finops_gateway,
            backup_alert=backup_alert,
            feishu_sync=feishu_sync_service,
            account_shield=account_shield,
        )

        whitebox_lab_service = WhiteboxLabService(
            core_db=core_db,
            public_vec=public_vec,
            private_vec=private_vec,
            settings=active_settings,
            pipeline_registry=pipeline_registry,
            layered_injector=layered_injector,
            estimator=finops_gateway.estimator,
        )
        floating_agent_service = FloatingAgentService(
            core_db=core_db,
            settings=active_settings,
            finops=finops_gateway,
            window_store=short_term_store,
            tech_advisor=tech_advisor_service,
            public_vec=public_vec,
            private_vec=private_vec,
        )

        app_instance.state.pipeline_registry = pipeline_registry
        app_instance.state.export_registry = export_registry
        app_instance.state.feishu_sync = feishu_sync_service
        app_instance.state.entity_graph = entity_graph_service
        app_instance.state.isolation = isolation_service
        app_instance.state.core_memory = core_memory_service
        app_instance.state.short_term_store = short_term_store
        app_instance.state.layered_injector = layered_injector
        app_instance.state.group_manager = group_manager_service
        app_instance.state.moderation_guard = moderation_guard
        app_instance.state.chat_orchestrator = chat_orchestrator
        app_instance.state.memory_proposals = memory_proposals_service
        app_instance.state.topic_digest = topic_digest_service
        app_instance.state.shadow_reindex = shadow_reindex_service
        app_instance.state.scheduler_jobs = scheduler_jobs_service
        app_instance.state.tech_advisor = tech_advisor_service
        app_instance.state.inspiration_board = inspiration_board_service
        app_instance.state.qzone = qzone_service
        app_instance.state.weekly_insight = weekly_insight_service
        app_instance.state.private_persona = private_persona_service
        app_instance.state.owner_scheduler = owner_scheduler_service
        app_instance.state.asr_router = asr_router
        app_instance.state.golden_eval = golden_eval_service
        app_instance.state.preflight = preflight_service
        app_instance.state.account_shield = account_shield
        app_instance.state.multi_group = multi_group_service
        app_instance.state.group_file_sync = group_file_sync_service
        app_instance.state.arsenal = arsenal_service
        app_instance.state.ingest_rules = ingest_rules_service
        app_instance.state.whitebox_lab = whitebox_lab_service
        app_instance.state.floating_agent = floating_agent_service
        app_instance.state.scheduler = scheduler

        try:
            yield
        finally:
            if scheduler is not None and scheduler.running:
                scheduler.shutdown(wait=False)
            await asyncio.wait_for(shadow_reindex_service.await_all_tasks(), timeout=5.0)
            await asyncio.wait_for(feishu_sync_service.drain(), timeout=5.0)
            await asyncio.wait_for(ingest_service.drain_background_tasks(), timeout=5.0)
            core_db.dispose()

    application = FastAPI(
        title="大肥鱼智能体系统 API",
        version=active_settings.app_version,
        lifespan=lifespan,
    )
    register_global_exception_handlers(application)
    application.state.settings = active_settings
    application.include_router(api_router)
    application.include_router(ingest_router)
    application.include_router(finops_router)
    application.include_router(pipeline_router)
    application.include_router(kb_router)
    application.include_router(evals_router)
    application.include_router(memories_router)
    application.include_router(ops_router)
    application.include_router(evolution_router)
    application.include_router(exports_router)
    application.include_router(advisor_board_router)
    application.include_router(qzone_router)
    application.include_router(insights_router)
    application.include_router(arsenal_router)
    application.include_router(lab_v2_router)
    application.include_router(floating_agent_router)
    application.include_router(multi_group_router)
    application.include_router(moderation_router)
    application.include_router(persona_router)
    application.include_router(ws_router)

    resolved_static_dir = (static_dir or (Path(__file__).resolve().parents[1] / "static")).resolve()
    if (resolved_static_dir / "index.html").is_file():
        assets_dir = resolved_static_dir / "assets"
        if assets_dir.is_dir():
            application.mount(
                "/assets", StaticFiles(directory=str(assets_dir)), name="static-assets"
            )

        reserved_prefixes = ("api/", "ws/", "assets/", "docs/", "redoc/")
        reserved_exact = frozenset({"api", "ws", "docs", "redoc", "openapi.json"})

        @application.get("/{full_path:path}", include_in_schema=False)
        def spa_fallback(full_path: str) -> FileResponse:
            normalized = full_path.lstrip("/")
            if normalized in reserved_exact or normalized.startswith(reserved_prefixes):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
            if normalized:
                try:
                    candidate = (resolved_static_dir / normalized).resolve()
                except OSError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND, detail="Not Found"
                    ) from exc
                if (
                    candidate != resolved_static_dir
                    and candidate.is_relative_to(resolved_static_dir)
                    and candidate.is_file()
                ):
                    return FileResponse(path=candidate)
            return FileResponse(
                path=resolved_static_dir / "index.html",
                headers={"Cache-Control": "no-cache"},
            )

    return application


app = create_app()
