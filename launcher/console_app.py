"""大肥鱼智能体系统 V2.0 — 容器外独立轻量图形化控制面板（tkinter）。

安全与架构约束：
1. 独立于 Docker 容器运行（显式绑定 backend/.venv/Scripts/pythonw.exe），容器崩溃时仍可自救；
2. 严守铁律 #6：本地直写 deploy/.env，写入前自动生成 deploy/.env.bak，界面回显强制打码，绝不走 Web API 传明文；
3. 严守 V2-NFR-03：绝不向界面吐出裸英文 Traceback，所有异常统一转译为人话 + 可执行建议；
4. 严守命名卷防呆还原协议：四步原子还原 dafeiyu_db_vol（热备快照 -> 停服 -> 临时容器原子替换+清WAL+integrity_check -> 重启健康轮询）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# 确保以脚本方式启动时可导入同目录下的 vpn_guard
_LAUNCHER_DIR = Path(__file__).resolve().parent
if str(_LAUNCHER_DIR) not in sys.path:
    sys.path.insert(0, str(_LAUNCHER_DIR))

from vpn_guard import evaluate_vpn_risk

_CST = timedelta(hours=8)
_SECRET_KEY_HINTS = (
    "PASSWORD",
    "SECRET",
    "TOKEN",
    "API_KEY",
    "WEBHOOK",
)
_SECRET_REDACT_RE = re.compile(
    r"(?i)(sk-[A-Za-z0-9_-]{6,}|zp-[A-Za-z0-9_-]{6,}|Bearer\s+[A-Za-z0-9._-]+|p_skey=[^;\s]+|skey=[^;\s]+)"
)
_EDITABLE_ENV_FIELDS: tuple[tuple[str, str, bool], ...] = (
    ("BOT_QQ_ACCOUNT", "机器人 QQ 小号", False),
    ("MASTER_QQ_ID", "主人 QQ 号（最高权限）", False),
    ("TARGET_GROUP_ID", "默认主孵化群号", False),
    ("TARGET_GROUP_IDS", "多群白名单（逗号分隔）", False),
    ("VPN_GUARD_ENABLED", "启动前 VPN 强拦截 (true/false)", False),
    ("SILICONFLOW_API_KEY", "硅基流动 API Key", True),
    ("DEEPSEEK_API_KEY", "DeepSeek API Key", True),
    ("ZHIPU_API_KEY", "智谱视觉 VLM Key", True),
    ("OLLAMA_API_KEY", "本地 Ollama 口令", True),
    ("WEB_ADMIN_PASSWORD", "Web 后台管理员密码", True),
    ("ONEBOT_WS_TOKEN", "OneBot WebSocket 密钥", True),
    ("FEISHU_ENABLED", "飞书双 Wiki 开关 (true/false)", False),
    ("ALERT_FEISHU_WEBHOOK_URL", "掉线告警飞书 Webhook", True),
)


def now_cst_tag() -> str:
    return (datetime.now(UTC) + _CST).strftime("%Y%m%d_%H%M%S")


def translate_error_zh(exc: BaseException | str) -> str:
    """将底层异常统一转译为可读中文诊断与修复建议，严禁暴露裸英文堆栈。"""
    msg = str(exc or "").strip()
    lower = msg.lower()
    if isinstance(exc, FileNotFoundError) or "cannot find the file" in lower or "not found" in lower:
        return "未找到所需文件或 Docker 可执行程序，请核对 D:\\dafeiyu-workspace\\docker 目录或配置路径。"
    if isinstance(exc, PermissionError) or "access is denied" in lower or "permission" in lower:
        return "操作权限不足或目标文件正被占用，请关闭占用窗口或检查目录写入权限后重试。"
    if "dockerdesktoplinuxengine" in lower or "is the docker daemon running" in lower or "cannot connect to the docker" in lower:
        return "Docker Desktop 引擎尚未启动，请先在桌面或托盘打开 Docker Desktop，等待左下角变绿后再试。"
    if "timeout" in lower or "timed out" in lower:
        return "操作或网络探测超时，请检查本机负载、Docker 响应或代理设置后重试。"
    if "integrity_check" in lower:
        return "数据库完整性校验未通过，系统已自动回滚至还原前快照，现网数据未受影响。"
    if "zip" in lower and ("bad" in lower or "corrupt" in lower):
        return "所选备份 ZIP 文件已损坏或格式无效，请更换其他备份文件。"
    clean_msg = _SECRET_REDACT_RE.sub("***", msg)
    if len(clean_msg) > 160:
        clean_msg = clean_msg[:160] + "..."
    return f"执行未完成，请核查配置与服务状态后重试（详情：{clean_msg or '未知错误'}）。"


def mask_env_value(key: str, value: str) -> str:
    """对敏感环境变量执行不可逆打码展示。"""
    val = str(value or "").strip()
    if not val:
        return ""
    is_secret = any(hint in key.upper() for hint in _SECRET_KEY_HINTS)
    if not is_secret:
        return val
    if len(val) <= 6:
        return "****"
    if len(val) <= 10:
        return f"{val[:2]}****{val[-2:]}"
    return f"{val[:3]}****{val[-4:]}"


def parse_env_file(env_path: Path) -> dict[str, str]:
    """只读解析 .env 文件键值（保留原始顺序字典）。"""
    data: dict[str, str] = {}
    if not env_path.is_file():
        return data
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip()
    return data


def write_env_file_safe(env_path: Path, updates: dict[str, str]) -> Path | None:
    """宿主机本地安全直写 deploy/.env，写入前强制备份 .env.bak（严禁走 Web API）。"""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None
    if env_path.is_file():
        backup_path = env_path.with_name(".env.bak")
        shutil.copy2(env_path, backup_path)
        existing_lines = env_path.read_text(encoding="utf-8").splitlines()
    else:
        example_path = env_path.with_name(".env.example")
        existing_lines = (
            example_path.read_text(encoding="utf-8").splitlines()
            if example_path.is_file()
            else []
        )

    pending = {str(k).strip(): str(v).strip() for k, v in updates.items() if str(k).strip()}
    new_lines: list[str] = []
    seen: set[str] = set()
    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in pending:
                new_lines.append(f"{key}={pending[key]}")
                seen.add(key)
                continue
        new_lines.append(line)

    for key, val in pending.items():
        if key not in seen:
            new_lines.append(f"{key}={val}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return backup_path


def resolve_project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def resolve_docker_bin(env_path: Path | None = None) -> str:
    """按 .env -> 环境变量 -> D盘已知安装位 -> PATH 顺序解析 docker.exe。"""
    candidates: list[str] = []
    if env_path and env_path.is_file():
        env_map = parse_env_file(env_path)
        if env_map.get("DAFEIYU_DOCKER_BIN"):
            candidates.append(env_map["DAFEIYU_DOCKER_BIN"])
    if os.environ.get("DAFEIYU_DOCKER_BIN"):
        candidates.append(str(os.environ["DAFEIYU_DOCKER_BIN"]))
    candidates.append(r"D:\dafeiyu-workspace\docker\Program\resources\bin\docker.exe")
    which_docker = shutil.which("docker")
    if which_docker:
        candidates.append(which_docker)
    for cand in candidates:
        c = str(cand).strip()
        if c and Path(c).is_file():
            return c
    return "docker"


def run_cmd(
    args: list[str],
    *,
    cwd: Path | None = None,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    """统一无窗口子进程执行器（Windows 隐藏控制台闪窗 + UTF-8）。"""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    return subprocess.run(
        args,
        check=False,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creationflags,
    )


def get_disk_metrics_gb() -> dict[str, dict[str, Any]]:
    """读取 C/D 盘可用空间并评估 C 盘防爆预警状态。"""
    out: dict[str, dict[str, Any]] = {}
    for drive in ("C:", "D:"):
        target = Path(f"{drive}/")
        if not target.exists():
            continue
        usage = shutil.disk_usage(target)
        free_gb = round(usage.free / (1024**3), 2)
        total_gb = round(usage.total / (1024**3), 2)
        out[drive] = {
            "free_gb": free_gb,
            "total_gb": total_gb,
            "low_warning": (drive == "C:" and free_gb < 15.0),
        }
    return out


def _http_get_json(url: str, *, timeout: float = 2.0) -> tuple[bool, dict[str, Any], int]:
    t0 = time.perf_counter()
    req = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        ms = int((time.perf_counter() - t0) * 1000)
        return (200 <= resp.status < 400), (json.loads(raw) if raw.strip().startswith("{") else {}), ms


def probe_five_dimensions(
    *,
    project_root: Path,
    docker_bin: str | None = None,
) -> dict[str, Any]:
    """并发非阻断五维健康探针（总预算 <= 4.5s）：Docker&内存 / App / NapCat / Ollama / 备份。"""
    resolved_docker = docker_bin or resolve_docker_bin(project_root / "deploy" / ".env")
    backups_dir = project_root / "data" / "backups"

    def _probe_docker() -> dict[str, Any]:
        try:
            cp = run_cmd([resolved_docker, "stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}"], timeout=3.5)
            if cp.returncode != 0:
                return {"status": "fail", "summary": "Docker 引擎未启动或容器不可达"}
            lines = [ln.strip() for ln in cp.stdout.splitlines() if ln.strip()]
            dafeiyu_lines = [ln for ln in lines if "dafeiyu" in ln.lower()]
            if dafeiyu_lines:
                formatted = []
                for ln in dafeiyu_lines:
                    name, _, mem = ln.partition("|")
                    used_mem = mem.split("/")[0].strip() if mem else "?"
                    formatted.append(f"{name.strip()}: {used_mem}")
                summary = "\n".join(formatted)
            else:
                summary = "Docker 运行中（容器暂未启动）"
            return {"status": "pass" if dafeiyu_lines else "warn", "summary": summary}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"status": "fail", "summary": translate_error_zh(exc)}

    def _probe_app() -> dict[str, Any]:
        try:
            ok, data, ms = _http_get_json("http://127.0.0.1:8000/api/v1/system/health", timeout=2.0)
            if ok and data.get("status") == "ok":
                return {"status": "pass", "summary": f"在线正常（{ms}ms，v{data.get('version', '?')}）"}
            return {"status": "warn", "summary": "Web 服务响应异常"}
        except (urllib.error.URLError, OSError, ValueError):
            return {"status": "warn", "summary": "dafeiyu-app 未运行或正在启动中"}

    def _probe_napcat() -> dict[str, Any]:
        try:
            req = urllib.request.Request("http://127.0.0.1:6099/webui", method="GET")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            t0 = time.perf_counter()
            with opener.open(req, timeout=2.0) as resp:
                ms = int((time.perf_counter() - t0) * 1000)
                if 200 <= resp.status < 400:
                    return {"status": "pass", "summary": f"NapCat WebUI 在线（{ms}ms）"}
            return {"status": "warn", "summary": "NapCat 状态待确认"}
        except (urllib.error.URLError, OSError):
            return {"status": "warn", "summary": "dafeiyu-napcat 未运行"}

    def _probe_ollama() -> dict[str, Any]:
        try:
            ok, data, ms = _http_get_json("http://127.0.0.1:11434/api/tags", timeout=2.0)
            models = [str(m.get("name")) for m in (data.get("models") or []) if m.get("name")]
            if ok:
                return {"status": "pass", "summary": f"宿主机 Ollama 就绪（{len(models)} 个模型，{ms}ms）"}
            return {"status": "warn", "summary": "Ollama 未响应"}
        except (urllib.error.URLError, OSError, ValueError):
            return {"status": "warn", "summary": "宿主机 Ollama 未运行（不影响云端 API）"}

    def _probe_backups() -> dict[str, Any]:
        if not backups_dir.is_dir():
            return {"status": "warn", "summary": "尚无 backups 目录"}
        zips = sorted(backups_dir.glob("dafeiyu_backup_*.zip"), key=lambda p: p.name, reverse=True)
        if not zips:
            return {"status": "warn", "summary": "暂无历史热备快照"}
        latest = zips[0]
        size_mb = round(latest.stat().st_size / (1024 * 1024), 2)
        return {"status": "pass", "summary": f"最新热备 {latest.name}（{size_mb} MB）"}

    with ThreadPoolExecutor(max_workers=5) as pool:
        f_docker = pool.submit(_probe_docker)
        f_app = pool.submit(_probe_app)
        f_nap = pool.submit(_probe_napcat)
        f_oll = pool.submit(_probe_ollama)
        f_bak = pool.submit(_probe_backups)
        results = {
            "docker_wsl": f_docker.result(timeout=4.5),
            "dafeiyu_app": f_app.result(timeout=4.5),
            "napcat": f_nap.result(timeout=4.5),
            "ollama": f_oll.result(timeout=4.5),
            "backup": f_bak.result(timeout=4.5),
        }
    return results


def inspect_restore_zip(zip_path: Path) -> dict[str, Any]:
    """校验备份 ZIP 中必须包含三大物理库且不含越权路径或密钥文件。"""
    if not zip_path.is_file():
        raise FileNotFoundError(f"找不到备份文件：{zip_path}")
    required = {"db/core.db", "db/kb_public_vec.db", "db/kb_private_vec.db"}
    found: set[str] = set()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            norm = info.filename.replace("\\", "/").lstrip("/")
            if ".." in norm.split("/"):
                raise ValueError(f"备份包存在非法越权路径：{info.filename}")
            if ".env" in norm.lower():
                raise ValueError("安全拦截：备份包不应包含 .env 密钥文件")
            if norm in required:
                found.add(norm)
    missing = sorted(required - found)
    if missing:
        raise ValueError(f"备份包缺少必要数据库文件：{', '.join(missing)}")
    return {"zip_path": str(zip_path), "dbs": sorted(found)}


def restore_db_volume_atomic(
    *,
    zip_path: Path,
    project_root: Path,
    docker_bin: str | None = None,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    health_checker: Callable[[], bool] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """严格执行蓝图第 3.2 节四步命名卷 dafeiyu_db_vol 防呆原子还原协议。"""
    def _log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    inspect_restore_zip(zip_path)
    docker_exe = docker_bin or resolve_docker_bin(project_root / "deploy" / ".env")
    compose_file = str(project_root / "deploy" / "docker-compose.yml")
    exec_fn = runner or (lambda cmd: run_cmd(cmd, cwd=project_root, timeout=120.0))

    backups_dir = project_root / "data" / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    guard_zip = backups_dir / f"pre_restore_guard_{now_cst_tag()}.zip"

    # 步骤 1：还原前强制为当前命名卷生成防呆快照（若命名卷内已有库文件）
    _log("1/4 正在生成还原前防呆快照 pre_restore_guard_*.zip ...")
    with tempfile.TemporaryDirectory(prefix="dfy_guard_") as tmp_guard:
        guard_dir = Path(tmp_guard)
        snap_cp = exec_fn(
            [
                docker_exe,
                "run",
                "--rm",
                "-v",
                "dafeiyu_db_vol:/src_db:ro",
                "-v",
                f"{guard_dir}:/out_db",
                "deploy-dafeiyu-app:latest",
                "python",
                "-c",
                (
                    "import sqlite3, pathlib; "
                    "src=pathlib.Path('/src_db'); dst=pathlib.Path('/out_db'); "
                    "[sqlite3.connect(str(src/n)).backup(sqlite3.connect(str(dst/n))) "
                    "for n in ('core.db','kb_public_vec.db','kb_private_vec.db') if (src/n).exists()]"
                ),
            ]
        )
        if snap_cp.returncode == 0:
            with zipfile.ZipFile(guard_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for db_f in guard_dir.glob("*.db"):
                    zf.write(db_f, arcname=f"db/{db_f.name}")

    # 步骤 2：停止 dafeiyu-app 彻底释放 SQLite WAL 句柄
    _log("2/4 正在停止 dafeiyu-app 以释放 SQLite WAL 锁...")
    stop_cp = exec_fn([docker_exe, "compose", "-f", compose_file, "stop", "dafeiyu-app"])
    if stop_cp.returncode != 0:
        raise RuntimeError(f"停止 dafeiyu-app 失败：{stop_cp.stderr or stop_cp.stdout}")

    # 步骤 3：临时容器原子替换三库、清除 -wal/-shm 残片并校验 PRAGMA integrity_check
    _log("3/4 正在原子写入三物理库并执行完整性校验...")
    with tempfile.TemporaryDirectory(prefix="dfy_restore_") as tmp_stage:
        stage_dir = Path(tmp_stage)
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in ("db/core.db", "db/kb_public_vec.db", "db/kb_private_vec.db"):
                raw_bytes = zf.read(member)
                (stage_dir / Path(member).name).write_bytes(raw_bytes)

        replace_script = (
            "import shutil, sqlite3, pathlib; "
            "src=pathlib.Path('/src_stage'); dst=pathlib.Path('/target_db'); "
            "names=('core.db','kb_public_vec.db','kb_private_vec.db'); "
            "[p.unlink(missing_ok=True) for n in names for p in (dst/f'{n}-wal', dst/f'{n}-shm')]; "
            "[shutil.copy2(src/n, dst/n) for n in names]; "
            "checks=[sqlite3.connect(str(dst/n)).execute('PRAGMA integrity_check;').fetchone()[0] for n in names]; "
            "assert all(str(c).lower()=='ok' for c in checks), f'integrity_check failed: {checks}'; "
            "print('RESTORE_INTEGRITY_OK')"
        )
        rep_cp = exec_fn(
            [
                docker_exe,
                "run",
                "--rm",
                "-v",
                "dafeiyu_db_vol:/target_db",
                "-v",
                f"{stage_dir}:/src_stage:ro",
                "deploy-dafeiyu-app:latest",
                "python",
                "-c",
                replace_script,
            ]
        )
        if rep_cp.returncode != 0:
            # 完整性校验或替换失败时立即自动回滚步骤 1 快照
            if guard_zip.is_file():
                with tempfile.TemporaryDirectory(prefix="dfy_rollback_") as rb_dir:
                    rb_path = Path(rb_dir)
                    with zipfile.ZipFile(guard_zip, "r") as gzf:
                        for item in gzf.namelist():
                            if item.startswith("db/") and item.endswith(".db"):
                                (rb_path / Path(item).name).write_bytes(gzf.read(item))
                    exec_fn(
                        [
                            docker_exe,
                            "run",
                            "--rm",
                            "-v",
                            "dafeiyu_db_vol:/target_db",
                            "-v",
                            f"{rb_path}:/src_stage:ro",
                            "deploy-dafeiyu-app:latest",
                            "python",
                            "-c",
                            "import shutil, pathlib; src=pathlib.Path('/src_stage'); dst=pathlib.Path('/target_db'); [shutil.copy2(p, dst/p.name) for p in src.glob('*.db')]",
                        ]
                    )
            exec_fn([docker_exe, "compose", "-f", compose_file, "up", "-d", "dafeiyu-app"])
            raise RuntimeError(f"integrity_check 失败并已触发回滚：{rep_cp.stderr or rep_cp.stdout}")

    # 步骤 4：重启 dafeiyu-app 并轮询健康检查
    _log("4/4 正在重启 dafeiyu-app 并等待健康绿灯...")
    up_cp = exec_fn([docker_exe, "compose", "-f", compose_file, "up", "-d", "dafeiyu-app"])
    if up_cp.returncode != 0:
        raise RuntimeError(f"重启 dafeiyu-app 失败：{up_cp.stderr or up_cp.stdout}")

    def _default_health() -> bool:
        try:
            ok, data, _ = _http_get_json("http://127.0.0.1:8000/api/v1/system/health", timeout=2.0)
            return ok and data.get("status") == "ok"
        except (urllib.error.URLError, OSError, ValueError):
            return False

    check_fn = health_checker or _default_health
    healthy = False
    for _ in range(10):
        if check_fn():
            healthy = True
            break
        time.sleep(1.5)

    return {
        "restored_from": str(zip_path),
        "guard_snapshot": str(guard_zip) if guard_zip.is_file() else "",
        "healthy": healthy,
    }


def read_napcat_webui_token(
    *,
    project_root: Path,
    docker_bin: str | None = None,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> str:
    """从运行中的 dafeiyu-napcat 容器只读读取本地 WebUI 登录密钥。"""
    docker_exe = docker_bin or resolve_docker_bin(project_root / "deploy" / ".env")
    exec_fn = runner or (lambda cmd: run_cmd(cmd, cwd=project_root, timeout=10.0))
    cp = exec_fn(
        [
            docker_exe,
            "exec",
            "dafeiyu-napcat",
            "node",
            "-e",
            "const fs=require('fs');const j=JSON.parse(fs.readFileSync('/app/napcat/config/webui.json','utf8'));console.log(j.token||'');",
        ]
    )
    if cp.returncode != 0:
        raise RuntimeError(cp.stderr or cp.stdout or "无法读取 NapCat 配置，请确认容器已启动")
    token = (cp.stdout or "").strip().splitlines()[-1].strip() if (cp.stdout or "").strip() else ""
    if not token:
        raise ValueError("NapCat WebUI 配置文件中暂未设置登录密钥")
    return token


def trigger_online_backup_now(
    *,
    project_root: Path,
    docker_bin: str | None = None,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """借助运行中的 dafeiyu-app 容器立即执行一次 SQLite 在线安全热备至 data/backups/。"""
    docker_exe = docker_bin or resolve_docker_bin(project_root / "deploy" / ".env")
    exec_fn = runner or (lambda cmd: run_cmd(cmd, cwd=project_root, timeout=60.0))
    py_code = (
        "import json; "
        "from app.config import get_settings; "
        "from app.db.core import CoreDatabaseManager; "
        "from app.services.backup_alert import BackupAndAlertService; "
        "s=get_settings(); db=CoreDatabaseManager(s.core_db_path); "
        "info=BackupAndAlertService(core_db=db, settings=s)._run_online_backup_sync(); "
        "db.dispose(); print(json.dumps(info, ensure_ascii=False))"
    )
    cp = exec_fn([docker_exe, "exec", "dafeiyu-app", "python", "-c", py_code])
    if cp.returncode != 0:
        raise RuntimeError(cp.stderr or cp.stdout or "热备执行失败，请确认 dafeiyu-app 已启动")
    lines = [ln.strip() for ln in (cp.stdout or "").splitlines() if ln.strip().startswith("{")]
    if not lines:
        raise RuntimeError("热备未返回有效清单信息")
    return json.loads(lines[-1])


def clean_docker_dangling(
    *,
    project_root: Path,
    docker_bin: str | None = None,
    runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, str]:
    """安全清理悬空 Docker 镜像与构建缓存（绝不触碰 dafeiyu_db_vol 数据卷）。"""
    docker_exe = docker_bin or resolve_docker_bin(project_root / "deploy" / ".env")
    exec_fn = runner or (lambda cmd: run_cmd(cmd, cwd=project_root, timeout=60.0))
    img_res = exec_fn([docker_exe, "image", "prune", "-f"])
    bld_res = exec_fn([docker_exe, "builder", "prune", "-f"])
    if img_res.returncode != 0 or bld_res.returncode != 0:
        raise RuntimeError(img_res.stderr or bld_res.stderr or "Docker 缓存清理失败")
    return {
        "image_prune": (img_res.stdout or "").strip(),
        "builder_prune": (bld_res.stdout or "").strip(),
    }


def export_sanitized_diagnostics_zip(
    *,
    project_root: Path,
    output_dir: Path | None = None,
    docker_bin: str | None = None,
) -> Path:
    """导出脱敏排障诊断包（严禁包含任何 .env 明文密钥、Token 或密码）。"""
    target_dir = output_dir or (project_root / "data" / "backups")
    target_dir.mkdir(parents=True, exist_ok=True)
    out_zip = target_dir / f"dafeiyu_diagnostics_{now_cst_tag()}.zip"

    env_map = parse_env_file(project_root / "deploy" / ".env")
    masked_env = {k: mask_env_value(k, v) for k, v in env_map.items()}
    vpn_res = evaluate_vpn_risk(vpn_guard_enabled=env_map.get("VPN_GUARD_ENABLED", "true").lower() != "false")
    disks = get_disk_metrics_gb()

    docker_exe = docker_bin or resolve_docker_bin(project_root / "deploy" / ".env")
    docker_ps = ""
    app_logs = ""
    try:
        ps_cp = run_cmd([docker_exe, "ps", "-a", "--format", "table {{.Names}}\t{{.Status}}\t{{.Ports}}"], timeout=4.0)
        docker_ps = _SECRET_REDACT_RE.sub("***", ps_cp.stdout or ps_cp.stderr or "")
        log_cp = run_cmd([docker_exe, "logs", "--tail", "80", "dafeiyu-app"], timeout=4.0)
        app_logs = _SECRET_REDACT_RE.sub("***", log_cp.stdout or log_cp.stderr or "")
    except (OSError, subprocess.SubprocessError):
        docker_ps = "Docker 未运行或不可达"

    diag_summary = {
        "generated_at": now_cst_tag(),
        "disks_gb": disks,
        "vpn_guard": vpn_res.to_dict(),
        "env_masked": masked_env,
    }
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diagnostics_summary.json", json.dumps(diag_summary, ensure_ascii=False, indent=2))
        zf.writestr("docker_ps.txt", docker_ps)
        zf.writestr("dafeiyu_app_tail.txt", app_logs)
    return out_zip


def configure_windows_delayed_autostart(
    enable: bool,
    *,
    project_root: Path,
    startup_dir: Path | None = None,
) -> Path:
    """在 Windows 用户启动目录创建或移除 25 秒延迟启动脚本（不改注册表/服务，完全可逆）。"""
    target_dir = startup_dir or (
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    )
    script_path = target_dir / "DafeiyuControlDelayedStart.cmd"
    if not enable:
        script_path.unlink(missing_ok=True)
        return script_path
    target_dir.mkdir(parents=True, exist_ok=True)
    launcher_cmd = project_root / "launcher" / "start_console.cmd"
    content = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "timeout /t 25 /nobreak >nul\r\n"
        f'start "" "{launcher_cmd}"\r\n'
    )
    script_path.write_bytes(content.encode("utf-8"))
    return script_path


def launch_gui() -> None:
    """启动粉·紫·白艺术化工作区控制面板。"""
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk

    project_root = resolve_project_root()
    env_path = project_root / "deploy" / ".env"
    compose_file = project_root / "deploy" / "docker-compose.yml"
    guide_path = _LAUNCHER_DIR / "offline_guide.md"

    root = tk.Tk()
    root.title("大肥鱼智能体系统 V2.0 — 独立运维控制面板")
    root.geometry("980x700")
    root.minsize(860, 620)
    root.configure(bg="#FFF9FC")

    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TFrame", background="#FFF9FC")
    style.configure("Card.TFrame", background="#FFFFFF", relief="solid", borderwidth=1)
    style.configure("TLabel", background="#FFF9FC", foreground="#3B0764", font=("Microsoft YaHei UI", 10))
    style.configure("Card.TLabel", background="#FFFFFF", foreground="#3B0764", font=("Microsoft YaHei UI", 10))
    style.configure("Title.TLabel", background="#FDF2F8", foreground="#581C87", font=("Microsoft YaHei UI", 14, "bold"))
    style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=6)
    style.configure("Primary.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=6)

    # 顶栏
    header = tk.Frame(root, bg="#FDF2F8", highlightbackground="#E9D5FF", highlightthickness=1, padx=16, pady=12)
    header.pack(fill="x", padx=14, pady=(12, 8))
    tk.Label(
        header,
        text="大肥鱼智能体 V2.0 · 独立安全控制面板",
        bg="#FDF2F8",
        fg="#581C87",
        font=("Microsoft YaHei UI", 14, "bold"),
    ).pack(side="left")
    disk_var = tk.StringVar(value="磁盘检测中...")
    tk.Label(header, textvariable=disk_var, bg="#FDF2F8", fg="#7E22CE", font=("Microsoft YaHei UI", 9)).pack(side="right")

    # 五维状态灯卡片
    status_frame = tk.Frame(root, bg="#FFFFFF", highlightbackground="#F3E8FF", highlightthickness=1, padx=12, pady=10)
    status_frame.pack(fill="x", padx=14, pady=4)
    light_vars: dict[str, tk.StringVar] = {}
    light_labels: dict[str, tk.Label] = {}
    titles = (
        ("docker_wsl", "Docker & 内存"),
        ("dafeiyu_app", "Web 后端"),
        ("napcat", "QQ NapCat"),
        ("ollama", "本机 Ollama"),
        ("backup", "热备快照"),
    )
    for col, (key, title) in enumerate(titles):
        box = tk.Frame(status_frame, bg="#FAF5FF", padx=8, pady=6)
        box.grid(row=0, column=col, sticky="nsew", padx=4)
        status_frame.columnconfigure(col, weight=1)
        tk.Label(box, text=title, bg="#FAF5FF", fg="#6B21A8", font=("Microsoft YaHei UI", 9, "bold")).pack(anchor="w")
        var = tk.StringVar(value="检测中...")
        lbl = tk.Label(box, textvariable=var, bg="#FAF5FF", fg="#4C1D95", font=("Microsoft YaHei UI", 8), wraplength=175, justify="left")
        lbl.pack(anchor="w", pady=(2, 0))
        light_vars[key] = var
        light_labels[key] = lbl

    # Notebook 主功能区
    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=14, pady=8)

    tab_ops = ttk.Frame(nb)
    tab_env = ttk.Frame(nb)
    tab_guide = ttk.Frame(nb)
    nb.add(tab_ops, text=" 一键运维与安全护盾 ")
    nb.add(tab_env, text=" 本地 .env 脱敏配置 ")
    nb.add(tab_guide, text=" 离线排障速查手册 ")

    # 日志输出区
    log_box = scrolledtext.ScrolledText(tab_ops, height=12, bg="#FFFFFF", fg="#3B0764", font=("Consolas", 9), wrap="word")

    def append_log(msg: str) -> None:
        def _do() -> None:
            log_box.insert("end", f"[{now_cst_tag()[-6:]}] {msg}\n")
            log_box.see("end")

        root.after(0, _do)

    def refresh_status() -> None:
        def _worker() -> None:
            try:
                disks = get_disk_metrics_gb()
                c_free = disks.get("C:", {}).get("free_gb", "?")
                d_free = disks.get("D:", {}).get("free_gb", "?")
                warn_txt = " ⚠️C盘偏紧" if disks.get("C:", {}).get("low_warning") else ""
                root.after(0, lambda: disk_var.set(f"C盘余 {c_free}GB{warn_txt} | D盘余 {d_free}GB"))
                res = probe_five_dimensions(project_root=project_root)
                for k, info in res.items():
                    st = info["status"]
                    prefix = "✅ " if st == "pass" else ("⚠️ " if st == "warn" else "❌ ")
                    color = "#15803D" if st == "pass" else ("#B45309" if st == "warn" else "#B91C1C")
                    root.after(0, lambda key=k, txt=prefix + info["summary"], c=color: (light_vars[key].set(txt), light_labels[key].config(fg=c)))
            except Exception as exc:  # noqa: BLE001
                append_log(translate_error_zh(exc))

        threading.Thread(target=_worker, daemon=True).start()

    vpn_var = tk.StringVar(value="VPN/出口状态：待检测（启动 NapCat 前自动执行强拦截）")
    vpn_bar = tk.Label(tab_ops, textvariable=vpn_var, bg="#FDF2F8", fg="#581C87", font=("Microsoft YaHei UI", 9, "bold"), anchor="w", padx=10, pady=6)
    vpn_bar.pack(fill="x", padx=8, pady=(8, 4))

    def check_vpn_ui() -> bool:
        env_map = parse_env_file(env_path)
        guard_on = env_map.get("VPN_GUARD_ENABLED", "true").strip().lower() != "false"
        res = evaluate_vpn_risk(vpn_guard_enabled=guard_on)
        prefix = "✅ " if res.risk_level == "SAFE" else ("⚠️ " if res.risk_level == "WARN" else "🛑 ")
        vpn_var.set(f"{prefix}{res.summary_zh}")
        append_log(res.summary_zh)
        if not res.allowed:
            messagebox.showerror("启动已强拦截（防 QQ 异地封号）", f"{res.summary_zh}\n\n建议操作：\n{res.remediation_zh}")
        return res.allowed

    def safe_start_all() -> None:
        if not check_vpn_ui():
            return

        def _worker() -> None:
            try:
                docker_exe = resolve_docker_bin(env_path)
                append_log("正在启动 dafeiyu-app 与 dafeiyu-napcat 容器...")
                cp = run_cmd([docker_exe, "compose", "-f", str(compose_file), "up", "-d"], cwd=project_root, timeout=90.0)
                if cp.returncode != 0:
                    raise RuntimeError(cp.stderr or cp.stdout)
                append_log("✅ 双容器启动命令已成功下发，正在刷新状态灯...")
                refresh_status()
            except Exception as exc:  # noqa: BLE001
                msg = translate_error_zh(exc)
                append_log(f"❌ {msg}")
                root.after(0, lambda: messagebox.showerror("启动失败", msg))

        threading.Thread(target=_worker, daemon=True).start()

    def stop_all() -> None:
        def _worker() -> None:
            try:
                docker_exe = resolve_docker_bin(env_path)
                append_log("正在安全停止容器...")
                cp = run_cmd([docker_exe, "compose", "-f", str(compose_file), "stop"], cwd=project_root, timeout=60.0)
                if cp.returncode != 0:
                    raise RuntimeError(cp.stderr or cp.stdout)
                append_log("✅ 容器已安全停止。")
                refresh_status()
            except Exception as exc:  # noqa: BLE001
                msg = translate_error_zh(exc)
                append_log(f"❌ {msg}")
                root.after(0, lambda: messagebox.showerror("停止失败", msg))

        threading.Thread(target=_worker, daemon=True).start()

    def rebuild_update() -> None:
        if not check_vpn_ui():
            return
        if not messagebox.askyesno("安全重建更新", "将重新构建 dafeiyu-app 镜像并重启服务（数据保存在 dafeiyu_db_vol 不会丢失），确认继续？"):
            return

        def _worker() -> None:
            try:
                docker_exe = resolve_docker_bin(env_path)
                append_log("正在重构建镜像并安全更新重启（约 1~4 分钟）...")
                cp = run_cmd([docker_exe, "compose", "-f", str(compose_file), "up", "-d", "--build", "dafeiyu-app"], cwd=project_root, timeout=360.0)
                if cp.returncode != 0:
                    raise RuntimeError(cp.stderr or cp.stdout)
                append_log("✅ 镜像重建与更新完成。")
                refresh_status()
            except Exception as exc:  # noqa: BLE001
                msg = translate_error_zh(exc)
                append_log(f"❌ {msg}")
                root.after(0, lambda: messagebox.showerror("更新失败", msg))

        threading.Thread(target=_worker, daemon=True).start()

    def wizard_restore() -> None:
        backups_dir = project_root / "data" / "backups"
        picked = filedialog.askopenfilename(
            title="选择要还原的大肥鱼备份 ZIP",
            initialdir=str(backups_dir if backups_dir.is_dir() else project_root),
            filetypes=[("大肥鱼备份包", "*.zip")],
        )
        if not picked:
            return
        zip_file = Path(picked)
        try:
            inspect_restore_zip(zip_file)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("备份包校验失败", translate_error_zh(exc))
            return
        if not messagebox.askyesno(
            "确认执行四步防呆原子还原",
            f"即将还原：{zip_file.name}\n\n系统将自动先打防呆快照 -> 停服 -> 原子校验替换三库 -> 重启验证。确认执行？",
        ):
            return

        def _worker() -> None:
            try:
                res = restore_db_volume_atomic(zip_path=zip_file, project_root=project_root, log_cb=append_log)
                append_log(f"✅ 还原完成！健康态={'绿灯' if res['healthy'] else '启动中'}")
                refresh_status()
            except Exception as exc:  # noqa: BLE001
                msg = translate_error_zh(exc)
                append_log(f"❌ {msg}")
                root.after(0, lambda: messagebox.showerror("还原已中止或回滚", msg))

        threading.Thread(target=_worker, daemon=True).start()

    def prune_cache_ui() -> None:
        if not messagebox.askyesno("清理无用 Docker 缓存", "将安全清理悬空镜像与旧构建缓存（绝不删除数据库命名卷 dafeiyu_db_vol），确认继续？"):
            return

        def _worker() -> None:
            try:
                res = clean_docker_dangling(project_root=project_root)
                append_log(f"✅ 清理完成：{res['image_prune'] or '无悬空镜像'} | {res['builder_prune'] or '无多余构建缓存'}")
                refresh_status()
            except Exception as exc:  # noqa: BLE001
                msg = translate_error_zh(exc)
                append_log(f"❌ {msg}")
                root.after(0, lambda: messagebox.showerror("清理失败", msg))

        threading.Thread(target=_worker, daemon=True).start()

    def export_diag_ui() -> None:
        def _worker() -> None:
            try:
                out = export_sanitized_diagnostics_zip(project_root=project_root)
                append_log(f"✅ 已导出脱敏排障包：{out}")
                root.after(0, lambda: messagebox.showinfo("导出成功", f"脱敏排障包已保存：\n{out}"))
            except Exception as exc:  # noqa: BLE001
                msg = translate_error_zh(exc)
                append_log(f"❌ {msg}")
                root.after(0, lambda: messagebox.showerror("导出失败", msg))

        threading.Thread(target=_worker, daemon=True).start()

    def backup_now_ui() -> None:
        def _worker() -> None:
            try:
                append_log("正在执行三物理库在线安全热备...")
                info = trigger_online_backup_now(project_root=project_root)
                size_mb = round(int(info.get("size_bytes", 0)) / (1024 * 1024), 2)
                fname = info.get("filename", "dafeiyu_backup.zip")
                append_log(f"✅ 热备完成：{fname}（{size_mb} MB，保存于 dafeiyu/data/backups/）")
                refresh_status()
                root.after(0, lambda: messagebox.showinfo("热备成功", f"已生成安全热备快照：\n{fname}（{size_mb} MB）"))
            except Exception as exc:  # noqa: BLE001
                msg = translate_error_zh(exc)
                append_log(f"❌ {msg}")
                root.after(0, lambda: messagebox.showerror("热备失败", msg))

        threading.Thread(target=_worker, daemon=True).start()

    def copy_napcat_token_ui() -> None:
        def _worker() -> None:
            try:
                tok = read_napcat_webui_token(project_root=project_root)

                def _show_and_copy() -> None:
                    root.clipboard_clear()
                    root.clipboard_append(tok)
                    append_log("✅ 已读取 NapCat WebUI 登录密钥并自动复制到剪贴板。")
                    messagebox.showinfo(
                        "NapCat WebUI 登录密钥",
                        f"当前本机 NapCat 登录密钥：\n\n{tok}\n\n（已自动复制到剪贴板，打开扫码页后直接 Ctrl+V 粘贴即可）",
                    )

                root.after(0, _show_and_copy)
            except Exception as exc:  # noqa: BLE001
                msg = translate_error_zh(exc)
                append_log(f"❌ {msg}")
                root.after(0, lambda: messagebox.showerror("读取密钥失败", msg))

        threading.Thread(target=_worker, daemon=True).start()

    btn_grid = ttk.Frame(tab_ops)
    btn_grid.pack(fill="x", padx=8, pady=4)
    actions = [
        ("▶ 一键安全启动", safe_start_all),
        ("■ 安全停止容器", stop_all),
        ("↻ 安全重建更新", rebuild_update),
        ("🛡 复检 VPN 出口", lambda: threading.Thread(target=check_vpn_ui, daemon=True).start()),
        ("🌐 打开 Web 后台", lambda: webbrowser.open("http://127.0.0.1:8000")),
        ("📱 打开 NapCat 扫码", lambda: webbrowser.open("http://127.0.0.1:6099/webui")),
        ("🔑 复制 NapCat 密钥", copy_napcat_token_ui),
        ("💾 立即热备三库", backup_now_ui),
        ("♻️ 防呆还原向导", wizard_restore),
        ("🧹 清理 Docker 缓存", prune_cache_ui),
        ("📦 导出脱敏排障包", export_diag_ui),
        ("🔄 刷新五维状态", refresh_status),
    ]
    for idx, (label, fn) in enumerate(actions):
        b = ttk.Button(btn_grid, text=label, command=fn)
        b.grid(row=idx // 4, column=idx % 4, sticky="ew", padx=4, pady=4)
        btn_grid.columnconfigure(idx % 4, weight=1)

    autostart_bar = ttk.Frame(tab_ops)
    autostart_bar.pack(fill="x", padx=8, pady=2)
    ttk.Button(
        autostart_bar,
        text="⏰ 启用开机延迟自启（25秒）",
        command=lambda: (
            configure_windows_delayed_autostart(True, project_root=project_root),
            append_log("✅ 已注册 Windows 开机 25 秒延迟启动脚本。"),
        ),
    ).pack(side="left", padx=(0, 8))
    ttk.Button(
        autostart_bar,
        text="关闭开机自启",
        command=lambda: (
            configure_windows_delayed_autostart(False, project_root=project_root),
            append_log("ℹ️ 已移除开机自启脚本。"),
        ),
    ).pack(side="left")

    log_box.pack(fill="both", expand=True, padx=8, pady=8)

    # 本地 .env 脱敏表单 Tab
    env_notice = tk.Label(
        tab_env,
        text="🔒 本表单仅通过宿主机本地文件读写 deploy/.env（保存前自动备份 .env.bak），密钥字段留空表示保持原值不变。",
        bg="#FDF2F8",
        fg="#6B21A8",
        font=("Microsoft YaHei UI", 9, "bold"),
        anchor="w",
        padx=10,
        pady=8,
    )
    env_notice.pack(fill="x", padx=8, pady=8)

    env_form = ttk.Frame(tab_env)
    env_form.pack(fill="both", expand=True, padx=12)
    env_entries: dict[str, tuple[tk.StringVar, bool]] = {}
    current_env = parse_env_file(env_path)
    for r_idx, (key, label_zh, is_secret) in enumerate(_EDITABLE_ENV_FIELDS):
        ttk.Label(env_form, text=f"{label_zh} ({key})").grid(row=r_idx, column=0, sticky="w", pady=3, padx=(0, 12))
        masked_hint = mask_env_value(key, current_env.get(key, ""))
        var = tk.StringVar(value="" if is_secret else current_env.get(key, ""))
        ent = ttk.Entry(env_form, textvariable=var, width=42, show="*" if is_secret else "")
        ent.grid(row=r_idx, column=1, sticky="ew", pady=3)
        ttk.Label(env_form, text=f"当前：{masked_hint or '未设置'}", foreground="#7E22CE").grid(
            row=r_idx, column=2, sticky="w", padx=10
        )
        env_entries[key] = (var, is_secret)
    env_form.columnconfigure(1, weight=1)

    def save_env_form() -> None:
        updates: dict[str, str] = {}
        for key, (var, is_secret) in env_entries.items():
            val = var.get().strip()
            if is_secret and not val:
                continue
            if not is_secret or val:
                updates[key] = val
        try:
            bak = write_env_file_safe(env_path, updates)
            append_log(f"✅ 已本地安全更新 deploy/.env（已留存备份：{bak.name if bak else '新建'}）。")
            messagebox.showinfo("保存成功", "配置已安全写入 deploy/.env 并留存 .env.bak；重启容器后生效。")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("保存失败", translate_error_zh(exc))

    ttk.Button(tab_env, text="💾 安全保存至本地 .env（自动备份 .env.bak）", command=save_env_form).pack(pady=10)

    # 离线手册 Tab
    guide_text = scrolledtext.ScrolledText(tab_guide, bg="#FFFFFF", fg="#3B0764", font=("Microsoft YaHei UI", 10), wrap="word")
    guide_text.pack(fill="both", expand=True, padx=8, pady=8)
    if guide_path.is_file():
        guide_text.insert("1.0", guide_path.read_text(encoding="utf-8"))
    else:
        guide_text.insert("1.0", "未找到离线手册文件 offline_guide.md。")
    guide_text.configure(state="disabled")

    refresh_status()
    root.mainloop()


if __name__ == "__main__":
    try:
        launch_gui()
    except (OSError, RuntimeError, ValueError, TypeError, ImportError, KeyError, AttributeError) as exc:
        err_zh = translate_error_zh(exc)
        try:
            (_LAUNCHER_DIR / "launcher_error.log").write_text(err_zh + "\n", encoding="utf-8")
        except OSError as log_exc:
            sys.stderr.write(f"写入日志失败: {type(log_exc).__name__}\n")
        try:
            import tkinter as _tk
            from tkinter import messagebox as _mb

            _r = _tk.Tk()
            _r.withdraw()
            _mb.showerror("控制面板启动异常", err_zh)
            _r.destroy()
        except (ImportError, OSError, RuntimeError) as ui_exc:
            sys.stderr.write(f"{err_zh} ({type(ui_exc).__name__})\n")
        raise SystemExit(1) from exc
