"""V2.0 启动前 0-Token VPN / 异地代理冲突强拦截门禁（AST 严禁导入任何 LLM Client）。"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

_CST = timedelta(hours=8)
_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _now_cst_iso() -> str:
    return (datetime.now(UTC) + _CST).isoformat(timespec="seconds")


def read_wininet_proxy() -> dict[str, Any]:
    """只读读取 Windows WinINet 系统代理设置（非 Windows 平台安全返回未启用）。"""
    if sys.platform != "win32":
        return {"enabled": False, "server": ""}
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled_val, _ = winreg.QueryValueEx(key, "ProxyEnable")
            try:
                server_val, _ = winreg.QueryValueEx(key, "ProxyServer")
            except OSError:
                server_val = ""
            return {"enabled": bool(enabled_val), "server": str(server_val or "").strip()}
    except OSError:
        return {"enabled": False, "server": ""}


def read_env_proxies() -> dict[str, str]:
    """读取当前进程代理环境变量（脱敏去除凭据）。"""
    out: dict[str, str] = {}
    for key in _PROXY_ENV_KEYS:
        val = str(os.environ.get(key) or "").strip()
        if val:
            if "@" in val and "://" in val:
                scheme, rest = val.split("://", 1)
                host_part = rest.split("@", 1)[-1]
                out[key] = f"{scheme}://***@{host_part}"
            else:
                out[key] = val
    return out


@dataclass(frozen=True)
class VpnGuardResult:
    """0-Token 宿主机网络与 VPN 风险探测结论。"""

    allowed: bool
    risk_level: str  # SAFE / WARN / BLOCK
    tun_or_overseas_detected: bool
    wininet_proxy_enabled: bool
    wininet_proxy_server: str
    env_proxies: dict[str, str]
    direct_exit_ip: str
    direct_exit_country: str
    direct_exit_region: str
    domestic_probe_ok: bool
    summary_zh: str
    remediation_zh: str
    checked_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _default_probe_endpoints(
    http_client_factory: Callable[[], httpx.Client] | None = None,
) -> dict[str, Any]:
    """直连对比国内外 IP 探针（显式绕过 HTTP_PROXY 捕获 TUN 全局接管）。"""
    result: dict[str, Any] = {
        "direct_exit_ip": "",
        "direct_exit_country": "",
        "direct_exit_region": "",
        "domestic_probe_ok": False,
        "overseas_reachable": False,
    }

    def _make_client() -> httpx.Client:
        if http_client_factory is not None:
            return http_client_factory()
        return httpx.Client(proxy=None, trust_env=False, timeout=2.5, follow_redirects=True)

    with _make_client() as client:
        for dom_url in (
            "https://myip.ipip.net",
            "https://whois.pconline.com.cn/ipJson.jsp?json=true",
        ):
            try:
                resp = client.get(dom_url)
                if resp.status_code == 200 and resp.text.strip():
                    result["domestic_probe_ok"] = True
                    break
            except (httpx.HTTPError, OSError, ValueError):
                continue

        try:
            r_intl = client.get("https://ipinfo.io/json")
            if r_intl.status_code == 200:
                result["overseas_reachable"] = True
                data = json.loads(r_intl.text or "{}")
                if isinstance(data, dict):
                    result["direct_exit_ip"] = str(data.get("ip") or "").strip()
                    result["direct_exit_country"] = str(data.get("country") or "").strip().upper()
                    region = str(data.get("region") or data.get("city") or "").strip()
                    result["direct_exit_region"] = region
        except (httpx.HTTPError, OSError, ValueError):
            pass

    return result


def evaluate_vpn_risk(
    *,
    vpn_guard_enabled: bool = True,
    probe_fn: Callable[[], dict[str, Any]] | None = None,
    wininet_reader: Callable[[], dict[str, Any]] | None = None,
    env_reader: Callable[[], dict[str, str]] | None = None,
) -> VpnGuardResult:
    """执行 0-Token VPN/异地代理强拦截评估。"""
    wininet = (wininet_reader or read_wininet_proxy)()
    env_proxies = (env_reader or read_env_proxies)()
    probe = (probe_fn or _default_probe_endpoints)()

    wininet_on = bool(wininet.get("enabled"))
    wininet_srv = str(wininet.get("server") or "").strip()
    exit_ip = str(probe.get("direct_exit_ip") or "").strip()
    exit_country = str(probe.get("direct_exit_country") or "").strip().upper()
    exit_region = str(probe.get("direct_exit_region") or "").strip()
    domestic_ok = bool(probe.get("domestic_probe_ok"))

    overseas_exit = bool(exit_country and exit_country != "CN")
    tun_suspected = overseas_exit or (bool(probe.get("overseas_reachable")) and not domestic_ok)

    if tun_suspected:
        loc_desc = f"{exit_country} {exit_region}".strip() or "境外节点"
        ip_desc = f"（当前直连出口 IP：{exit_ip}，归属：{loc_desc}）" if exit_ip else ""
        if vpn_guard_enabled:
            return VpnGuardResult(
                allowed=False,
                risk_level="BLOCK",
                tun_or_overseas_detected=True,
                wininet_proxy_enabled=wininet_on,
                wininet_proxy_server=wininet_srv,
                env_proxies=env_proxies,
                direct_exit_ip=exit_ip,
                direct_exit_country=exit_country,
                direct_exit_region=exit_region,
                domestic_probe_ok=domestic_ok,
                summary_zh=f"检测到 TUN / 全局代理接管或境外出口{ip_desc}，已强拦截启动 NapCat 防 QQ 小号异地风控强退。",
                remediation_zh=(
                    "请先关闭代理软件的 TUN（虚拟网卡/全局路由）模式，或将 Docker / NapCat 流量配置为国内直连分流，"
                    "确认直连出口恢复中国大陆后再点击「复检并启动」。"
                ),
                checked_at=_now_cst_iso(),
            )
        return VpnGuardResult(
            allowed=True,
            risk_level="WARN",
            tun_or_overseas_detected=True,
            wininet_proxy_enabled=wininet_on,
            wininet_proxy_server=wininet_srv,
            env_proxies=env_proxies,
            direct_exit_ip=exit_ip,
            direct_exit_country=exit_country,
            direct_exit_region=exit_region,
            domestic_probe_ok=domestic_ok,
            summary_zh=f"警告：检测到境外出口或 TUN 代理{ip_desc}，因 VPN 强拦截开关已关闭而暂放行。",
            remediation_zh="建议立即恢复直连并开启 VPN_GUARD_ENABLED=true。",
            checked_at=_now_cst_iso(),
        )

    if wininet_on or env_proxies:
        proxy_desc = wininet_srv or ", ".join(env_proxies.values())
        return VpnGuardResult(
            allowed=True,
            risk_level="WARN",
            tun_or_overseas_detected=False,
            wininet_proxy_enabled=wininet_on,
            wininet_proxy_server=wininet_srv,
            env_proxies=env_proxies,
            direct_exit_ip=exit_ip,
            direct_exit_country=exit_country,
            direct_exit_region=exit_region,
            domestic_probe_ok=domestic_ok,
            summary_zh=(
                f"系统开启了局部代理（{proxy_desc}），但直连出口未发生境外跳变，已安全放行。"
            ),
            remediation_zh="请保持 QQ / NapCat 走直连，切勿开启 TUN 全局接管。",
            checked_at=_now_cst_iso(),
        )

    return VpnGuardResult(
        allowed=True,
        risk_level="SAFE",
        tun_or_overseas_detected=False,
        wininet_proxy_enabled=False,
        wininet_proxy_server="",
        env_proxies={},
        direct_exit_ip=exit_ip,
        direct_exit_country=exit_country,
        direct_exit_region=exit_region,
        domestic_probe_ok=domestic_ok,
        summary_zh="本机直连网络正常，未检出 VPN / TUN 异地出口冲突，可安全启动 NapCat。",
        remediation_zh="",
        checked_at=_now_cst_iso(),
    )
