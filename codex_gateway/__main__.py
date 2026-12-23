from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import quote

from . import __version__
from .config import DEFAULT_CONFIG_PATH, GatewayConfigError
from .integration import gateway_api_base
from .secrets import SecretStoreError
from .server import GatewayHTTPServer
from .service import GatewayState


def _panel_base(cfg: dict) -> str:
    return gateway_api_base(cfg).removesuffix("/v1")


def _already_running(cfg: dict) -> bool:
    host = cfg["gateway"]["host"]
    if host == "localhost":
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    url = f"http://{host}:{cfg['gateway']['port']}/healthz"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=1.5) as response:
            data = json.loads(response.read().decode("utf-8"))
        return data.get("service") == "codex-gateway"
    except Exception:
        return False


def _print_checks(checks: list[dict]) -> None:
    symbols = {"ok": "[ OK ]", "warn": "[WARN]", "fail": "[FAIL]", "info": "[INFO]"}
    for check in checks:
        symbol = symbols.get(check["status"], "[ -- ]")
        print(f"  {symbol} {check['label']}: {check['detail']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Codex 聚合渠道网关")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开管理面板")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
        force=True,
    )
    logger = logging.getLogger("codex_gateway")
    print("=" * 64)
    print(f"  Codex 聚合渠道网关  v{__version__}")
    print("=" * 64)

    try:
        state = GatewayState(args.config, logger=logger)
    except (GatewayConfigError, SecretStoreError, OSError, ValueError) as exc:
        print(f"\n[FAIL] 启动自检失败：{exc}")
        return 2

    cfg = state.cfg
    print("\n启动自检：")
    _print_checks(state.checks)
    if any(check["status"] == "fail" for check in state.checks):
        print("\n[FAIL] 自检发现阻断项，网关未启动。请修复后重试。")
        return 2

    if _already_running(cfg):
        print("\n检测到该端口已有聚合网关在运行，本次不重复启动。")
        if not args.no_browser and not os.environ.get("CODEX_GATEWAY_NO_BROWSER"):
            webbrowser.open(
                f"{_panel_base(cfg)}/#token={quote(state.admin_token, safe='')}",
                new=2,
            )
        return 0

    try:
        server = GatewayHTTPServer(
            (cfg["gateway"]["host"], cfg["gateway"]["port"]),
            state,
        )
    except OSError as exc:
        print(f"\n[FAIL] 无法监听 {cfg['gateway']['host']}:{cfg['gateway']['port']}：{exc}")
        print("       请关闭占用该端口的程序，或修改 gateway.toml 里的 port 后重试。")
        return 2

    panel_url = f"{_panel_base(cfg)}/#token={quote(state.admin_token, safe='')}"
    print(f"\n网关地址：{gateway_api_base(cfg)}")
    print(f"管理面板：{_panel_base(cfg)}")
    print("提示：保持此窗口开启；关闭窗口或按 Ctrl+C 会停止网关。\n")
    logger.info("网关已启动，模型 %d 个，渠道 %d 个", len(cfg["models"]), len(cfg["upstreams"]))

    if not args.no_browser and not os.environ.get("CODEX_GATEWAY_NO_BROWSER"):
        try:
            opened = webbrowser.open(panel_url, new=2)
            if not opened:
                logger.warning("系统没有返回可用的默认浏览器；请重新双击桌面启动脚本")
        except Exception as exc:
            logger.warning("自动打开浏览器失败：%s；请重新双击桌面启动脚本", exc)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n正在停止网关…")
    finally:
        server.server_close()
        print("网关已退出。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
