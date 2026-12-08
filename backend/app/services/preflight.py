"""0-Token 一键全链路绿灯自检（Preflight）服务（严禁 import LLM/HTTP，严禁泄露明文凭据）。"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.adapters.onebot_v11 import OneBotV11Adapter
from app.config import Settings, is_placeholder_or_empty
from app.db.core import CoreDatabaseManager
from app.db.init_db import DEFAULT_PROFILE_ID
from app.db.vectors import PrivateVectorStore, PublicVectorStore
from app.gateway.finops_breaker import FinOpsGateway
from app.pipeline.text_utils import now_cst_iso
from app.services.backup_alert import BackupAndAlertService
from app.services.ingest import IngestService

logger = logging.getLogger(__name__)


class PreflightService:
    """汇总 6 大运行维度的 0-Token 健康诊断服务。"""

    def __init__(
        self,
        *,
        core_db: CoreDatabaseManager,
        public_vec: PublicVectorStore,
        private_vec: PrivateVectorStore,
        settings: Settings,
        onebot: OneBotV11Adapter,
        ingest: IngestService,
        finops: FinOpsGateway,
        backup_alert: BackupAndAlertService,
        feishu_sync: Any | None = None,
        account_shield: Any | None = None,
        vpn_probe: Callable[[], Any] | None = None,
        qzone_probe: Callable[[], Any] | None = None,
    ) -> None:
        self.core_db = core_db
        self.public_vec = public_vec
        self.private_vec = private_vec
        self.settings = settings
        self.onebot = onebot
        self.ingest = ingest
        self.finops = finops
        self.backup_alert = backup_alert
        self.feishu_sync = feishu_sync
        self.account_shield = account_shield
        self.vpn_probe = vpn_probe
        self.qzone_probe = qzone_probe

    async def run_check(self) -> dict[str, Any]:
        """在 <= 5s 内并发执行 7 大核心维度 + V2 扩展护盾/QZone 探针，单维度异常不阻断其余检查结果。"""
        core_tasks = [
            self._run_timed("napcat_ws", "NapCatQQ 协议通道", self._check_napcat_ws),
            self._run_timed("group_admin_role", "目标群绑定与群管权限", self._check_group_admin_role),
            self._run_timed("backfill_readiness", "断连补拉与附件落盘权限", self._check_backfill),
            self._run_timed("model_providers", "四级模型密钥与 FinOps 状态", self._check_providers),
            self._run_timed("backup_and_alerts", "每日安全备份与掉线告警通道", self._check_backup_alerts),
            self._run_timed("databases_and_vectors", "三物理库与安全鉴权基线", self._check_databases),
            self._run_timed("feishu_wiki", "飞书双 Wiki 同步通道", self._check_feishu_wiki),
        ]
        v2_tasks = [
            self._run_timed("account_shield_and_vpn", "QQ 账号安全护盾与 VPN 门禁", self._check_account_shield_and_vpn),
            self._run_timed("qzone_cookie_health", "QQ 空间 Cookie 有效期探针", self._check_qzone_cookie_health),
        ]
        try:
            raw_all = await asyncio.wait_for(
                asyncio.gather(*(core_tasks + v2_tasks), return_exceptions=True), timeout=5.0
            )
            norm_all = [
                c
                if isinstance(c, dict)
                else {
                    "key": "preflight_task_error",
                    "title": "单项自检异常保护",
                    "status": "fail",
                    "blocking": False,
                    "duration_ms": 0,
                    "summary": f"检查异常：{type(c).__name__}",
                    "details": {"error": str(c)},
                    "remediation": "请查看后端日志定位异常原因。",
                }
                for c in raw_all
            ]
            checks = norm_all[: len(core_tasks)]
            v2_probes = norm_all[len(core_tasks) :]
        except TimeoutError:
            checks = [
                {
                    "key": "preflight_timeout",
                    "title": "全链路自检超时保护",
                    "status": "fail",
                    "blocking": True,
                    "duration_ms": 5000,
                    "summary": "自检总耗时超过 5 秒上限",
                    "details": {},
                    "remediation": "请检查磁盘响应或容器连接状态后重试。",
                }
            ]
            v2_probes = []

        statuses = [c["status"] for c in checks] + [p["status"] for p in v2_probes]
        blocking_count = sum(1 for c in checks if c["blocking"]) + sum(
            1 for p in v2_probes if p.get("blocking")
        )
        if "fail" in statuses:
            overall = "fail"
        elif "warn" in statuses:
            overall = "warn"
        else:
            overall = "pass"

        by_key = {c["key"]: c for c in checks}
        v2_by_key = {p["key"]: p for p in v2_probes}
        napcat_ok = by_key.get("napcat_ws", {}).get("status") == "pass"
        db_ok = by_key.get("databases_and_vectors", {}).get("status") != "fail"
        prov_details = by_key.get("model_providers", {}).get("details") or {}
        ai_ready = bool(prov_details.get("economy_ready")) and bool(
            prov_details.get("embedding_ready")
        )
        feishu_ok = by_key.get("feishu_wiki", {}).get("status") == "pass"
        shield_ok = v2_by_key.get("account_shield_and_vpn", {}).get("status") != "fail"

        return {
            "overall_status": overall,
            "blocking_count": blocking_count,
            "checked_at": now_cst_iso(),
            "capabilities": {
                "web_kb_ready": db_ok,
                "qq_capture_ready": napcat_ok and db_ok,
                "ai_pipeline_ready": ai_ready and db_ok,
                "feishu_sync_ready": feishu_ok,
                "account_shield_ready": shield_ok,
            },
            "checks": checks,
            "v2_probes": v2_probes,
        }

    async def _check_account_shield_and_vpn(self) -> dict[str, Any]:
        shield_st = self.account_shield.get_status() if self.account_shield is not None else {}
        if self.vpn_probe is not None:
            try:
                raw_probe = self.vpn_probe()
                if inspect.isawaitable(raw_probe):
                    vpn_res = await asyncio.wait_for(raw_probe, timeout=1.5)
                else:
                    vpn_res = raw_probe
                if isinstance(vpn_res, dict) and self.account_shield is not None:
                    shield_st = self.account_shield.record_vpn_status(
                        status=str(vpn_res.get("risk_level") or vpn_res.get("status") or "UNKNOWN"),
                        summary=str(vpn_res.get("summary_zh") or vpn_res.get("summary") or ""),
                    )
            except (TimeoutError, RuntimeError, ValueError, OSError) as exc:
                logger.debug("跳过 VPN 外部探针回调: %s", exc)

        vpn_status = str(shield_st.get("vpn_risk_status") or "UNKNOWN").upper()
        if shield_st.get("disconnect_protection_locked"):
            return {
                "status": "warn",
                "blocking": False,
                "summary": f"账号处于防二次封号停机锁：{shield_st.get('disconnect_lock_reason') or '待核查'}",
                "details": shield_st,
                "remediation": "请核查直连网络并重新扫码后，在驾驶舱或控制面板解除停机锁。",
            }
        if vpn_status == "BLOCK":
            return {
                "status": "warn",
                "blocking": False,
                "summary": shield_st.get("vpn_risk_summary") or "检测到 VPN / TUN 异地出口风险",
                "details": shield_st,
                "remediation": "请关闭代理软件 TUN 全局模式，避免 QQ 小号异地风控强退。",
            }
        if shield_st.get("quiet_nursing_mode") or shield_st.get("emergency_global_mute"):
            return {
                "status": "warn",
                "blocking": False,
                "summary": "已开启静默养号或紧急静默总闸（0-Token 采集正常，对外发送已停）",
                "details": shield_st,
                "remediation": "确认账号安全后可随时在系统护盾面板恢复对外发言。",
            }
        return {
            "status": "pass",
            "blocking": False,
            "summary": "账号安全护盾正常（全账号级频控与 VPN 门禁就绪）",
            "details": shield_st,
            "remediation": "",
        }

    async def _check_qzone_cookie_health(self) -> dict[str, Any]:
        if self.qzone_probe is not None:
            try:
                raw_q = self.qzone_probe()
                res = (
                    await asyncio.wait_for(raw_q, timeout=1.5)
                    if inspect.isawaitable(raw_q)
                    else raw_q
                )
                if isinstance(res, dict):
                    return {
                        "status": str(res.get("status") or "pass"),
                        "blocking": False,
                        "summary": str(res.get("summary") or "QQ 空间 Cookie 探针完成"),
                        "details": res.get("details") or {},
                        "remediation": str(res.get("remediation") or ""),
                    }
            except (TimeoutError, RuntimeError, ValueError, OSError) as exc:
                return {
                    "status": "warn",
                    "blocking": False,
                    "summary": f"QQ 空间 Cookie 只读探针超时或异常：{type(exc).__name__}",
                    "details": {},
                    "remediation": "不影响日常群聊，发说说前可手动测试 Cookie。",
                }

        snap = self.onebot.status_snapshot()
        if not snap.get("connected"):
            return {
                "status": "pass",
                "blocking": False,
                "summary": "OneBot 当前未连接，跳过 QQ 空间 Cookie 实时探针（0 阻塞）",
                "details": {"connected": False},
                "remediation": "",
            }
        try:
            res = await asyncio.wait_for(
                self.onebot.call_api("get_cookies", {"domain": "qzone.qq.com"}),
                timeout=1.5,
            )
            raw_cookie = ""
            if isinstance(res, dict):
                if "cookies" not in res and "cookie" not in res:
                    return {
                        "status": "pass",
                        "blocking": False,
                        "summary": "协议端未返回 cookies 字段，已跳过 QQ 空间实时探针（0 阻塞）",
                        "details": {"connected": True, "cookie_checked": False},
                        "remediation": "",
                    }
                raw_cookie = str(res.get("cookies") or res.get("cookie") or "")
            elif isinstance(res, str):
                raw_cookie = res
            has_skey = ("p_skey=" in raw_cookie) or ("skey=" in raw_cookie)
            if has_skey:
                return {
                    "status": "pass",
                    "blocking": False,
                    "summary": "QQ 空间 p_skey Cookie 有效就绪",
                    "details": {"connected": True, "cookie_valid": True},
                    "remediation": "",
                }
            return {
                "status": "warn",
                "blocking": False,
                "summary": "QQ 空间 Cookie 暂未获取到 p_skey（发表说说前需在 NapCat 刷新登录态）",
                "details": {"connected": True, "cookie_valid": False},
                "remediation": "请前往 NapCat WebUI 确认空间登录状态。",
            }
        except (TimeoutError, RuntimeError, ValueError, OSError):
            return {
                "status": "warn",
                "blocking": False,
                "summary": "QQ 空间 Cookie 探针响应超时（已跳过不阻断）",
                "details": {"connected": True, "cookie_valid": False},
                "remediation": "不影响日常采集与 Web 管理台。",
            }

    async def _check_feishu_wiki(self) -> dict[str, Any]:
        if self.feishu_sync is not None:
            return await self.feishu_sync.preflight_probe()
        return {
            "status": "pass",
            "blocking": False,
            "summary": "飞书双 Wiki 同步未启用（纯本地 + Markdown 双轨模式 0 阻塞运行）",
            "details": {"runtime_enabled": False},
            "remediation": "",
        }

    async def _run_timed(self, key: str, title: str, fn: Any) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            result = await fn()
        except (RuntimeError, ValueError, OSError, SQLAlchemyError, AttributeError, TypeError) as exc:
            result = {
                "status": "fail",
                "blocking": False,
                "summary": f"检查异常：{type(exc).__name__}",
                "details": {"error": str(exc)},
                "remediation": "请查看后端日志定位异常原因。",
            }
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return {
            "key": key,
            "title": title,
            "status": result["status"],
            "blocking": bool(result.get("blocking", False)),
            "duration_ms": elapsed_ms,
            "summary": result["summary"],
            "details": result.get("details", {}),
            "remediation": result.get("remediation", ""),
        }

    async def _check_napcat_ws(self) -> dict[str, Any]:
        snap = self.onebot.status_snapshot()
        token_ok = not is_placeholder_or_empty(self.settings.onebot_ws_token)
        connected = bool(snap.get("connected"))
        hb_age = snap.get("heartbeat_age_sec")
        timeout_sec = int(self.settings.onebot_heartbeat_timeout_sec)

        if not token_ok:
            return {
                "status": "warn",
                "blocking": False,
                "summary": "尚未配置 ONEBOT_WS_TOKEN（QQ 实时接入暂未就绪，Web 导入与知识库可独立使用）",
                "details": {"token_configured": False, "connected": connected},
                "remediation": "在 deploy/.env 中填写 ONEBOT_WS_TOKEN 并在 NapCatQQ 配置反向 WS。",
            }
        if not connected:
            return {
                "status": "warn",
                "blocking": False,
                "summary": "OneBot 反向 WebSocket 当前未连接（不影响 Web 后台清洗与知识库运维）",
                "details": {"token_configured": True, "connected": False},
                "remediation": "确认 NapCatQQ 容器已登录 QQ 并指向 ws://dafeiyu-app:8000/ws/onebot。",
            }
        if hb_age is not None and hb_age > timeout_sec:
            return {
                "status": "warn",
                "blocking": False,
                "summary": f"OneBot 心跳已超时 {int(hb_age)}s（阈值 {timeout_sec}s）",
                "details": {"connected": True, "heartbeat_age_sec": hb_age},
                "remediation": "检查 QQ 账号是否掉线或重启 NapCatQQ 容器。",
            }
        return {
            "status": "pass",
            "blocking": False,
            "summary": "OneBot 反向 WebSocket 在线且心跳正常",
            "details": {"connected": True, "heartbeat_age_sec": hb_age},
            "remediation": "",
        }

    async def _check_group_admin_role(self) -> dict[str, Any]:
        target_gid = self.settings.target_group_id.strip()
        with self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT qq_group_id, group_name, bot_group_role "
                    "FROM group_profiles WHERE id = :pid"
                ),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()

        role = str(prof["bot_group_role"] or "UNKNOWN") if prof else "UNKNOWN"
        bound_gid = str(prof["qq_group_id"] or "") if prof else target_gid
        snap = self.onebot.status_snapshot()
        if snap.get("connected") and bound_gid and self.settings.bot_qq_account.strip():
            try:
                res = await asyncio.wait_for(
                    self.onebot.get_group_member_info(
                        bound_gid, self.settings.bot_qq_account.strip()
                    ),
                    timeout=1.5,
                )
                live_role = str(res.get("role") or "").upper()
                if live_role in {"OWNER", "ADMIN", "MEMBER"}:
                    role = live_role
            except (TimeoutError, RuntimeError, ValueError, OSError) as exc:
                logger.debug("跳过实时群角色探针，降级读取缓存角色: %s", exc)

        if not bound_gid or not self.settings.master_qq_id.strip():
            return {
                "status": "warn",
                "blocking": False,
                "summary": "尚未绑定目标 QQ 群或主人 QQ 号",
                "details": {"group_bound": bool(bound_gid), "bot_group_role": role},
                "remediation": "在 deploy/.env 填入 TARGET_GROUP_ID、MASTER_QQ_ID 与 BOT_QQ_ACCOUNT。",
            }
        if role in {"OWNER", "ADMIN"}:
            return {
                "status": "pass",
                "blocking": False,
                "summary": f"目标群权限正常（当前角色：{role}）",
                "details": {"group_bound": True, "bot_group_role": role},
                "remediation": "",
            }
        return {
            "status": "warn",
            "blocking": False,
            "summary": f"当前群角色为 {role}，群文件扫描或群管提案可能受限",
            "details": {"group_bound": True, "bot_group_role": role},
            "remediation": "请在目标群授予机器人管理员权限后重新检测。",
        }

    async def _check_backfill(self) -> dict[str, Any]:
        status_info = dict(self.ingest.backfill_status or {})
        att_dir = self.settings.raw_attachments_dir
        dir_ready = att_dir.exists() and att_dir.is_dir()
        with self.core_db.session() as session:
            prof = session.execute(
                text(
                    "SELECT last_backfill_msg_id, last_backfill_time "
                    "FROM group_profiles WHERE id = :pid"
                ),
                {"pid": DEFAULT_PROFILE_ID},
            ).mappings().first()

        gap_warning = bool(status_info.get("gap_warning"))
        last_result = str(status_info.get("last_result") or "IDLE")
        details = {
            "raw_attachments_dir_ready": dir_ready,
            "last_result": last_result,
            "gap_warning": gap_warning,
            "last_backfill_msg_id": prof["last_backfill_msg_id"] if prof else None,
            "last_backfill_time": prof["last_backfill_time"] if prof else None,
        }
        if not dir_ready:
            return {
                "status": "fail",
                "blocking": True,
                "summary": "原始附件存储目录不存在或不可访问",
                "details": details,
                "remediation": "检查 data/raw_attachments 挂载权限并重启应用。",
            }
        if gap_warning or "FAILED" in last_result:
            return {
                "status": "warn",
                "blocking": False,
                "summary": "检测到断点补拉可能存在历史缺口或协议异常",
                "details": details,
                "remediation": "可通过「采集通道与历史补拉台」手动补拉或导入 PC QQ 聊天导出文件。",
            }
        return {
            "status": "pass",
            "blocking": False,
            "summary": f"附件落盘目录就绪，补拉状态：{last_result}",
            "details": details,
            "remediation": "",
        }

    async def _check_providers(self) -> dict[str, Any]:
        providers = self.finops.list_providers_masked()
        by_tier: dict[str, dict[str, int]] = {}
        for p in providers:
            tier = str(p["tier"])
            stat = by_tier.setdefault(tier, {"total": 0, "enabled_with_key": 0})
            stat["total"] += 1
            if p["is_enabled"] and p["has_api_key"]:
                stat["enabled_with_key"] += 1

        economy_ready = by_tier.get("ECONOMY_FREE", {}).get("enabled_with_key", 0) > 0
        embedding_ready = by_tier.get("EMBEDDING", {}).get("enabled_with_key", 0) > 0
        high_iq_ready = by_tier.get("HIGH_IQ_ON_DEMAND", {}).get("enabled_with_key", 0) > 0
        vlm_ready = by_tier.get("VLM", {}).get("enabled_with_key", 0) > 0

        summary_data = self.finops.get_summary(days=1)
        is_tripped = bool(summary_data["today_budget"].get("is_tripped"))

        details = {
            "economy_ready": economy_ready,
            "embedding_ready": embedding_ready,
            "high_iq_ready": high_iq_ready,
            "vlm_ready": vlm_ready,
            "budget_tripped": is_tripped,
            "tiers": by_tier,
        }
        if is_tripped:
            return {
                "status": "warn",
                "blocking": False,
                "summary": "今日 FinOps 预算已触发熔断（0-Token 采集与人工编辑不受影响，AI 检索/清洗暂停）",
                "details": details,
                "remediation": "前往 FinOps 控制台追加今日临时额度，或在群/私聊用 0-Token 指令解锁。",
            }
        if not economy_ready or not embedding_ready:
            return {
                "status": "warn",
                "blocking": False,
                "summary": "尚未配置经济对话或向量嵌入模型 API Key（0-Token 采集与 Web 知识库可正常工作，AI 初筛/向量化待配密钥后解锁）",
                "details": details,
                "remediation": "在 deploy/.env 填入至少 1 个模型 Key（如 SILICONFLOW_API_KEY）并重启容器。",
            }
        if not high_iq_ready or not vlm_ready:
            return {
                "status": "warn",
                "blocking": False,
                "summary": "基础 AI 模型已就绪，高智商或视觉 VLM 备用 Key 尚未填全",
                "details": details,
                "remediation": "按需补充 DEEPSEEK_API_KEY / ZHIPU_API_KEY 以解锁多模态与深思路由。",
            }
        return {
            "status": "pass",
            "blocking": False,
            "summary": "四级模型路由密钥均已配置且预算未熔断",
            "details": details,
            "remediation": "",
        }

    async def _check_backup_alerts(self) -> dict[str, Any]:
        backups_dir = self.settings.backups_dir
        dir_ok = backups_dir.exists() and backups_dir.is_dir()
        backups = self.backup_alert.list_backups() if dir_ok else []
        feishu_alert = bool(self.settings.alert_feishu_webhook_url.strip())
        smtp_alert = bool(
            self.settings.alert_smtp_host.strip()
            and self.settings.alert_smtp_user.strip()
            and self.settings.alert_smtp_password.strip()
            and self.settings.alert_to_email.strip()
        )
        details = {
            "backups_dir_ready": dir_ok,
            "backup_count": len(backups),
            "latest_backup": backups[0]["filename"] if backups else None,
            "feishu_alert_configured": feishu_alert,
            "smtp_alert_configured": smtp_alert,
        }
        if not dir_ok:
            return {
                "status": "fail",
                "blocking": True,
                "summary": "备份目录不可用",
                "details": details,
                "remediation": "检查 data/backups 目录权限。",
            }
        if not feishu_alert and not smtp_alert:
            return {
                "status": "warn",
                "blocking": False,
                "summary": f"本地备份正常（已有 {len(backups)} 份），但尚未配置断连备用告警通道",
                "details": details,
                "remediation": "建议在 deploy/.env 配置 ALERT_FEISHU_WEBHOOK_URL 或 SMTP 邮件告警。",
            }
        return {
            "status": "pass",
            "blocking": False,
            "summary": f"备份与告警通道均就绪（现有备份 {len(backups)} 份）",
            "details": details,
            "remediation": "",
        }

    async def _check_databases(self) -> dict[str, Any]:
        pragmas = self.core_db.verify_pragmas()
        objects = self.core_db.inspect_schema_objects()
        pub_health = self.public_vec.health_check()
        priv_health = self.private_vec.health_check()

        with self.core_db.session() as session:
            regs = session.execute(
                text(
                    "SELECT visibility_scope, table_name, chunk_count "
                    "FROM vector_index_registry WHERE status = 'ACTIVE'"
                )
            ).mappings().all()

        missing_vec_tables: list[str] = []
        for reg in regs:
            tname = str(reg["table_name"])
            cnt = int(reg["chunk_count"] or 0)
            store = (
                self.public_vec if reg["visibility_scope"] == "PUBLIC_GROUP" else self.private_vec
            )
            if cnt > 0 and not store.table_exists(tname):
                missing_vec_tables.append(tname)

        strong_pwd = not is_placeholder_or_empty(self.settings.web_admin_password)
        fixed_jwt = not self.settings.jwt_secret_is_ephemeral
        details = {
            "journal_mode": pragmas["journal_mode"],
            "foreign_keys": pragmas["foreign_keys"],
            "table_count": len(objects["tables"]),
            "public_vec_ok": bool(pub_health.get("sqlite_vec_version")),
            "private_vec_ok": bool(priv_health.get("sqlite_vec_version")),
            "missing_active_vector_tables": missing_vec_tables,
            "strong_admin_password": strong_pwd,
            "persistent_jwt_secret": fixed_jwt,
        }
        if pragmas["journal_mode"] != "wal" or pragmas["foreign_keys"] != 1 or missing_vec_tables:
            return {
                "status": "fail",
                "blocking": True,
                "summary": "核心数据库 PRAGMA 或活跃向量物理表异常",
                "details": details,
                "remediation": "请核对数据卷挂载与 Alembic 迁移完整性。",
            }
        if not strong_pwd or not fixed_jwt:
            return {
                "status": "warn",
                "blocking": False,
                "summary": "三物理库与 sqlite-vec 健康；存在弱密码或临时 JWT 密钥安全提醒",
                "details": details,
                "remediation": "上线前请配置 WEB_ADMIN_PASSWORD 与 64 位随机 JWT_SECRET_KEY。",
            }
        return {
            "status": "pass",
            "blocking": False,
            "summary": f"三物理库 WAL/FK 与 sqlite-vec 正常（共 {len(objects['tables'])} 张表/虚表）",
            "details": details,
            "remediation": "",
        }
