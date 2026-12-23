from __future__ import annotations

import os
import re
import shutil
import tomllib
from datetime import datetime
from pathlib import Path

from .config import PROVIDER_ID, atomic_write_text


class IntegrationError(RuntimeError):
    pass


# Codex Desktop only shows a reasoning level when it appears in both the model
# catalog and its own allowlist.  Its older default allowlist omits max, even
# when a custom catalog correctly declares that level.
DESKTOP_REASONING_EFFORTS = (
    "low",
    "medium",
    "high",
    "xhigh",
    "ultra",
    "max",
    "persistent",
)


def gateway_api_base(cfg: dict) -> str:
    host = cfg["gateway"]["host"]
    if host == "localhost":
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{cfg['gateway']['port']}/v1"


def provider_block(cfg: dict, provider_id: str = PROVIDER_ID) -> str:
    return "\n".join(
        [
            f"[model_providers.{provider_id}]",
            'name = "Local Aggregator"',
            f'base_url = "{gateway_api_base(cfg)}"',
            'env_key = "CODEX_GATEWAY_TOKEN"',
            'wire_api = "responses"',
            "request_max_retries = 5",
            "stream_max_retries = 10",
        ]
    )


def _set_top_level(text: str, key: str, rendered_value: str) -> str:
    lines = text.splitlines(keepends=True)
    header = next(
        (
            i
            for i, line in enumerate(lines)
            if line.lstrip().startswith("[") and not line.lstrip().startswith("#")
        ),
        len(lines),
    )
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    replaced = False
    for i in range(header):
        if pattern.match(lines[i]):
            if not replaced:
                lines[i] = f"{key} = {rendered_value}\n"
                replaced = True
            else:
                lines[i] = ""
    if not replaced:
        insert_at = header
        while insert_at > 0 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, f"{key} = {rendered_value}\n")
    return "".join(lines)


def _strip_provider_block(text: str, provider_id: str) -> str:
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    skipping = False
    target = re.compile(
        rf"^\s*\[model_providers\.{re.escape(provider_id)}\]\s*(?:#.*)?$"
    )
    for line in lines:
        if target.match(line):
            skipping = True
            continue
        if skipping and re.match(r"^\s*\[", line):
            skipping = False
        if not skipping:
            out.append(line)
    return "".join(out).rstrip() + "\n"


def _set_desktop_reasoning_efforts(text: str, values: list[str]) -> str:
    """Update the Desktop reasoning allowlist without touching other settings."""

    lines = text.splitlines()
    header_re = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
    table_start = None
    for index, line in enumerate(lines):
        match = header_re.match(line)
        if match and match.group(1).strip() == "desktop":
            table_start = index
            break

    rendered = "enabled-reasoning-efforts = " + _toml_quote(values)
    if table_start is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines.extend(["", "[desktop]", rendered])
        return "\n".join(lines) + "\n"

    table_end = len(lines)
    for index in range(table_start + 1, len(lines)):
        if header_re.match(lines[index]):
            table_end = index
            break

    key_re = re.compile(r"^\s*enabled-reasoning-efforts\s*=")
    key_start = next(
        (index for index in range(table_start + 1, table_end) if key_re.match(lines[index])),
        None,
    )
    if key_start is None:
        lines.insert(table_start + 1, rendered)
        return "\n".join(lines) + "\n"

    # The array may have been formatted across several lines.  Find its closing
    # bracket while ignoring brackets inside quoted strings.
    depth = 0
    in_string = False
    escaped = False
    key_end = None
    for index in range(key_start, table_end):
        for char in lines[index]:
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    key_end = index + 1
                    break
        if key_end is not None:
            break
    if key_end is None:
        raise IntegrationError("现有 Codex 配置中的 enabled-reasoning-efforts 无法解析，未修改")
    lines[key_start:key_end] = [rendered]
    return "\n".join(lines) + "\n"


def apply_codex_config(
    cfg: dict,
    codex_path: Path,
    catalog_path: Path,
    gateway_token: str,
    *,
    provider_id: str = PROVIDER_ID,
    env_writer=os.environ.__setitem__,
) -> dict:
    if not cfg.get("models"):
        raise IntegrationError("请先在面板中至少添加一个模型，再接入 ChatGPT")
    existing = ""
    backup: Path | None = None
    if codex_path.exists():
        existing = codex_path.read_text(encoding="utf-8-sig")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = codex_path.with_name(f"{codex_path.name}.bak-gateway-{stamp}")
        shutil.copy2(codex_path, backup)
    try:
        source = tomllib.loads(existing) if existing.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise IntegrationError(f"现有 Codex 配置不是合法 TOML，未修改：{exc}") from exc
    aliases = {m["alias"] for m in cfg["models"]}
    current_model = source.get("model")
    chosen_model = current_model if current_model in aliases else cfg["models"][0]["alias"]
    catalog_abs = str(catalog_path.resolve())
    text = _strip_provider_block(existing, provider_id)
    text = _set_top_level(text, "model_provider", f'"{provider_id}"')
    text = _set_top_level(text, "model", _toml_quote(chosen_model))
    text = _set_top_level(text, "model_catalog_json", _toml_quote(catalog_abs))
    desktop_efforts = list(DESKTOP_REASONING_EFFORTS)
    desktop = source.get("desktop")
    if isinstance(desktop, dict):
        existing_efforts = desktop.get("enabled-reasoning-efforts")
        if isinstance(existing_efforts, list):
            # Preserve user additions such as "none" or "minimal"; older Codex
            # builds may accept them even though they are not in our defaults.
            for effort in existing_efforts:
                if isinstance(effort, str) and effort and effort not in desktop_efforts:
                    desktop_efforts.append(effort)
    text = _set_desktop_reasoning_efforts(text, desktop_efforts)
    text = text.rstrip() + "\n\n# Added by Codex Channel Gateway\n" + provider_block(
        cfg, provider_id
    ) + "\n"
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise IntegrationError(f"生成后的 Codex 配置未通过校验，未写入：{exc}") from exc
    provider = (parsed.get("model_providers") or {}).get(provider_id) or {}
    if provider.get("base_url") != gateway_api_base(cfg):
        raise IntegrationError("生成的 Codex 配置未通过回读校验")
    try:
        env_writer("CODEX_GATEWAY_TOKEN", gateway_token)
    except OSError as exc:
        raise IntegrationError(f"无法设置用户环境变量 CODEX_GATEWAY_TOKEN：{exc}") from exc
    try:
        atomic_write_text(codex_path, text)
    except OSError as exc:
        if backup and backup.exists():
            try:
                shutil.copy2(backup, codex_path)
            except OSError:
                pass
        raise IntegrationError(f"写入 Codex 配置失败：{exc}") from exc
    return {
        "model": chosen_model,
        "backup": str(backup) if backup else None,
        "provider_id": provider_id,
        "desktop_reasoning_efforts": desktop_efforts,
        "restart_required": True,
    }


def _toml_quote(value: str) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


def set_user_env(name: str, value: str) -> None:
    """Persist a user environment variable and notify top-level windows."""

    if os.name != "nt":
        os.environ[name] = value
        return
    import ctypes
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    os.environ[name] = value
    try:
        ctypes.windll.user32.SendMessageTimeoutW(
            0xFFFF, 0x001A, 0, "Environment", 0x0002, 3000, None
        )
    except Exception:
        # Registry update still takes effect for newly launched processes.
        pass


def integration_status(
    cfg: dict,
    codex_path: Path,
    catalog_path: Path,
    *,
    provider_id: str = PROVIDER_ID,
) -> dict:
    result = {
        "applied": False,
        "provider_id": provider_id,
        "gateway_base_url": gateway_api_base(cfg),
        "catalog_path": str(catalog_path.resolve()),
        "message": "尚未接入 ChatGPT",
        "current_model": None,
        "model_in_catalog": False,
    }
    if not codex_path.exists():
        return result
    try:
        source = tomllib.loads(codex_path.read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        result["message"] = f"无法读取 Codex 配置：{exc}"
        return result
    provider = (source.get("model_providers") or {}).get(provider_id) or {}
    aliases = {m["alias"] for m in cfg["models"]}
    current = source.get("model")
    result["current_model"] = current
    result["model_in_catalog"] = current in aliases
    applied = (
        source.get("model_provider") == provider_id
        and provider.get("base_url") == gateway_api_base(cfg)
        and provider.get("wire_api") == "responses"
        and provider.get("env_key") == "CODEX_GATEWAY_TOKEN"
    )
    catalog_ok = False
    configured_catalog = source.get("model_catalog_json")
    if isinstance(configured_catalog, str):
        try:
            catalog_ok = Path(configured_catalog).resolve() == catalog_path.resolve()
        except OSError:
            catalog_ok = False
    result["applied"] = bool(applied and catalog_ok)
    if result["applied"]:
        result["message"] = "已接入：ChatGPT 使用本地聚合网关和生成的模型目录"
    elif applied:
        result["message"] = "供应商已指向网关，但 model_catalog_json 未指向当前生成的模型目录"
    return result
